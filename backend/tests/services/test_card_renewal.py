from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx2
import orjson
import pytest
import time_machine
from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from src.enums.billing import (
    BalanceReasonEnum,
    BillingIntervalEnum,
    EntitlementHoldReasonEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import TaskSkipReasonEnum
from src.enums.notification import NotificationEventEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.payments.base import (
    ChargeOutcome,
    ChargeResult,
    CheckoutResult,
    WebhookEvent,
    WebhookEventType,
)
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.balance_entry import BalanceEntry
from src.models.billing import Invoice, Payment, Subscription
from src.models.financial_archive import FinancialArchive
from src.models.workspace import Workspace
from src.services.billing import resolve_entitlement
from src.services.ledger import apply_balance_delta
from src.services.payment import PaymentService
from src.services.payment_errors import RenewalPaymentPending
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY
from src.services.payment_reconciler import PaymentReconciler, mark_payment_failed
from src.services.subscription_cancel import cancel_subscription
from src.services.subscription_renewal import process_subscription_renewal
from src.services.subscription_state import (
    PROVIDER_OUTAGE_RECHECK,
    RETRY_DELAYS_DAYS,
    TERMINATION_FLOOR,
    termination_at,
)
from src.services.workspace import WorkspaceService
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.time_utils import utcnow


def _charging_provider(result: ChargeResult):
    provider = AsyncMock()
    provider.charge_saved = AsyncMock(return_value=result)
    return provider


async def _run_renewal(sub_id, provider):
    with (
        patch("src.services.subscription_renewal.create_card_provider", return_value=provider),
        patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock) as mock_kiq,
    ):
        result = await process_subscription_renewal(str(sub_id))
    return result, mock_kiq


async def test_cp_charge_saved_sends_the_merchant_initiated_contract():
    captured = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = orjson.loads(request.content)
        return httpx2.Response(200, json={"Success": True, "Model": {"TransactionId": 987654, "Status": "Completed"}})

    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))
    result = await provider.charge_saved(
        token="tok-abc",
        amount=2_490_000,
        currency="RUB",
        order_id="order-1",
        account_id="ws-1",
        description="Alloya — renewal",
        payer_phone="+79001112233",
    )

    assert result.outcome is ChargeOutcome.APPROVED
    assert result.provider_transaction_id == "987654"
    assert captured["url"].endswith("/payments/tokens/charge")
    assert captured["headers"]["x-request-id"] == "order-1"
    body = captured["body"]
    assert body["Amount"] == 24_900.0
    assert body["Token"] == "tok-abc"
    assert body["AccountId"] == "ws-1"
    assert body["InvoiceId"] == "order-1"
    assert body["TrInitiatorCode"] == 0
    assert body["PaymentScheduled"] == 1
    assert body["Payer"]["Phone"] == "+79001112233"


async def test_cp_charge_saved_decline_reports_the_reason():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "Success": False,
                "Model": {"TransactionId": 111, "Status": "Declined", "CardHolderMessage": "Недостаточно средств"},
            },
        )

    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))
    result = await provider.charge_saved(
        token="tok-abc",
        amount=100_000,
        currency="RUB",
        order_id="order-2",
        account_id="ws-1",
        description="Alloya — renewal",
        payer_phone=None,
    )

    assert result.outcome is ChargeOutcome.DECLINED
    assert result.provider_transaction_id == "111"
    assert "Недостаточно средств" in (result.error or "")


async def test_card_renewal_charges_the_token_and_advances_the_period(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    period_end = utcnow() + timedelta(hours=1)
    sub = await create_subscription(
        provider_token="tok-live",
        credit_balance=500_000,
        current_period_end=period_end,
        cycle_debit_minor=77_000,
        cycle_bundle_seconds_used=1234,
    )
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="42"))
    result, mock_kiq = await _run_renewal(sub.id, provider)

    assert result["status"] == "renewed"
    charge_call = provider.charge_saved.await_args.kwargs
    assert charge_call["token"] == "tok-live"
    assert charge_call["amount"] == test_billing_plan.monthly_price - 500_000
    assert charge_call["account_id"] == str(test_user.workspace_id)

    refreshed = (
        await db_session.execute(
            select(Subscription).options(selectinload(Subscription.plan)).where(Subscription.id == sub.id)
        )
    ).scalar_one()
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed.current_period_start == period_end
    assert refreshed.cycle_debit_minor == 77_000
    assert refreshed.cycle_bundle_seconds_used == 1234
    assert refreshed.credit_balance == 0

    payment = (await db_session.execute(select(Payment).where(Payment.subscription_id == sub.id))).scalar_one()
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.amount == test_billing_plan.monthly_price - 500_000
    assert payment.provider_transaction_id == "42"
    assert payment.received_amount == payment.amount
    assert payment.service_period_start == period_end
    assert payment.service_period_end == refreshed.current_period_end
    assert refreshed.funding_payment_id == payment.id

    ledger = (
        await db_session.execute(
            select(BalanceEntry).where(
                BalanceEntry.subscription_id == sub.id,
                BalanceEntry.reason == BalanceReasonEnum.RENEWAL_CHARGE,
            )
        )
    ).scalar_one()
    assert ledger.delta_minor == -500_000

    assert mock_kiq.await_args.kwargs["event"] == NotificationEventEnum.BILLING_RENEWED.value


@pytest.mark.parametrize("change", ["delete_partner", "delete_customer", "refer_direct_customer"])
async def test_card_renewal_freezes_partner_attribution_before_charge(committed_billing_world, change):
    world = committed_billing_world
    async with db_context() as db:
        partner = Workspace(name="Partner", slug=f"partner-{uuid4().hex}")
        db.add(partner)
        await db.flush()
        partner_id = partner.id
        workspace = await db.get(Workspace, world.workspace_id)
        original_partner_id = None if change == "refer_direct_customer" else partner_id
        workspace.partner_id = original_partner_id
        sub = await db.get(Subscription, world.subscription_id)
        sub.provider_token = "renewal-token"
        sub.current_period_end = utcnow() + timedelta(hours=1)
        await apply_balance_delta(
            db, sub, 200_000 - sub.credit_balance, BalanceReasonEnum.PLAN_CHANGE_CHARGE, {"fixture": "renewal"}
        )
        await db.commit()
    snapshots = []

    async def charge(**kwargs):
        async with db_context() as db:
            payment = await db.get(Payment, UUID(kwargs["order_id"]))
            snapshots.append(payment.partner_workspace_id)
            if change == "refer_direct_customer":
                workspace = await db.get(Workspace, world.workspace_id)
                workspace.partner_id = partner_id
                await db.commit()
            else:
                await WorkspaceService(db).delete_workspace(
                    partner_id if change == "delete_partner" else world.workspace_id
                )
        return ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="renewal-attribution-paid")

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED))
    provider.charge_saved.side_effect = charge
    result, _ = await _run_renewal(world.subscription_id, provider)
    assert result["status"] == ("financial_review" if change == "delete_customer" else "renewed")
    assert snapshots == [original_partner_id]
    async with db_context() as db:
        payment = await db.get(Payment, UUID(result["payment_id"]))
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.partner_workspace_id == original_partner_id
        assert payment.provider_data[PARTNER_ATTRIBUTION_CAPTURED_KEY] is True
        assert payment.provider_data["credit_applied"] == 200_000


async def test_card_renewal_decline_walks_the_retry_ladder(db_session, test_user, create_subscription):
    sub = await create_subscription(provider_token="tok-declined", current_period_end=utcnow() - timedelta(days=3))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.DECLINED, error="Недостаточно средств"))
    result, mock_kiq = await _run_renewal(sub.id, provider)

    assert result["status"] == "past_due"
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.status == SubscriptionStatusEnum.PAST_DUE
    assert refreshed.dunning_attempts == 1
    assert refreshed.next_retry_at is not None

    payment = (await db_session.execute(select(Payment).where(Payment.subscription_id == sub.id))).scalar_one()
    assert payment.status == PaymentStatusEnum.FAILED
    assert mock_kiq.await_args.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value


async def test_card_renewal_decline_after_exhausted_ladder_suspends_access_for_the_contract_floor(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(
        provider_token="tok-dead",
        current_period_end=utcnow() - timedelta(days=1),
        status=SubscriptionStatusEnum.PAST_DUE,
        dunning_attempts=4,
    )
    phone = await create_phone_number(
        phone_number="+74950000601",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.ACTIVE,
        sip_provider_resource_id="exolve-floor",
    )
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.DECLINED, error="Карта заблокирована"))
    result, mock_kiq = await _run_renewal(sub.id, provider)

    assert result["status"] == "past_due"
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.status == SubscriptionStatusEnum.PAST_DUE
    assert refreshed.access_suspended_at is not None
    assert refreshed.next_retry_at is not None
    assert termination_at(refreshed) - utcnow() > TERMINATION_FLOOR - timedelta(minutes=5)
    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.SUSPENDED
    assert phone.suspended_until == termination_at(refreshed)
    notice = mock_kiq.await_args.kwargs
    assert notice["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
    assert "приостановлен" in notice["subject"]
    assert termination_at(refreshed).strftime("%d.%m.%Y") in notice["body_text"]


async def test_a_suspended_subscription_is_terminated_only_after_the_contract_floor(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    sub = await create_subscription(
        provider_token="tok-dead",
        status=SubscriptionStatusEnum.PAST_DUE,
        dunning_attempts=4,
        current_period_end=utcnow() - timedelta(days=70),
        access_suspended_at=utcnow() - TERMINATION_FLOOR + timedelta(days=1),
        next_retry_at=utcnow() - timedelta(minutes=1),
    )
    phone = await create_phone_number(
        phone_number="+74950000602",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=termination_at(sub),
        sip_provider_resource_id="exolve-floor-2",
    )
    await db_session.commit()
    provider = _charging_provider(ChargeResult(ChargeOutcome.DECLINED, error="Карта заблокирована"))

    early, _ = await _run_renewal(sub.id, provider)
    await db_session.refresh(sub)
    assert early["status"] == "past_due"
    assert sub.status == SubscriptionStatusEnum.PAST_DUE

    with time_machine.travel(utcnow() + timedelta(days=2), tick=False):
        late, late_kiq = await _run_renewal(sub.id, provider)
    await db_session.refresh(sub)
    await db_session.refresh(phone)
    assert late == {"status": "cancelled", "reason": "unpaid_after_suspension"}
    assert sub.status == SubscriptionStatusEnum.CANCELLED
    assert phone.status == PhoneNumberStatusEnum.POOLED
    assert late_kiq.await_args.kwargs["event"] == NotificationEventEnum.BILLING_CANCELLED.value


async def test_paying_inside_the_floor_restores_access_and_revives_the_numbers(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_phone_number,
    create_payment,
):
    sub = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        dunning_attempts=4,
        credit_balance=100_000,
        current_period_end=utcnow() - timedelta(days=20),
        access_suspended_at=utcnow() - timedelta(days=10),
        next_retry_at=utcnow() + timedelta(days=3),
    )
    phone = await create_phone_number(
        phone_number="+74950000603",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        monthly_fee_minor=21_000,
        suspended_until=termination_at(sub),
        sip_provider_resource_id="exolve-floor-3",
    )
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-floor-recovery",
    )
    await db_session.commit()

    with patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock):
        await PaymentService(db_session).process_payment_webhook(
            WebhookEvent(WebhookEventType.PAYMENT_SUCCEEDED, "txn-floor-recovery", payment.amount, "RUB"),
            PaymentProviderEnum.CLOUDPAYMENTS,
        )

    await db_session.refresh(sub)
    await db_session.refresh(phone)
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.access_suspended_at is None
    assert sub.current_period_end > utcnow()
    assert phone.status == PhoneNumberStatusEnum.ACTIVE
    assert sub.credit_balance == 100_000 - 21_000


async def test_card_renewal_without_token_holds_within_the_paid_period(db_session, test_user, create_subscription):
    sub = await create_subscription(current_period_end=utcnow() + timedelta(hours=6))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED))
    result, _ = await _run_renewal(sub.id, provider)

    assert result["status"] == "skipped"
    assert result["reason"] == "no_token_within_grace"
    provider.charge_saved.assert_not_awaited()


async def test_card_renewal_without_token_past_grace_starts_the_ladder(db_session, test_user, create_subscription):
    sub = await create_subscription(current_period_end=utcnow() - timedelta(days=3))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED))
    result, mock_kiq = await _run_renewal(sub.id, provider)

    assert result["status"] == "past_due"
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.status == SubscriptionStatusEnum.PAST_DUE
    assert refreshed.dunning_attempts == 1
    assert refreshed.next_retry_at is not None
    provider.charge_saved.assert_not_awaited()
    assert mock_kiq.await_args.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value


async def test_successful_renewal_never_charges_twice(db_session, test_user, create_subscription):
    sub = await create_subscription(provider_token="tok-live", current_period_end=utcnow() + timedelta(hours=1))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="42"))
    first, _ = await _run_renewal(sub.id, provider)
    second, _ = await _run_renewal(sub.id, provider)

    assert first["status"] == "renewed"
    assert second["status"] == "skipped"
    assert provider.charge_saved.await_count == 1


async def test_webhook_success_stores_the_provider_token(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(current_period_end=utcnow() - timedelta(days=3))
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-token-1",
    )
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-token-1",
        amount=payment.amount,
        currency="RUB",
        token="tok-fresh",
        card_last_four="4242",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.provider_token == "tok-fresh"


async def test_a_topup_in_the_period_does_not_block_the_renewal(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(provider_token="tok-live", current_period_end=utcnow() + timedelta(hours=1))
    await create_payment(
        amount=500_000,
        status=PaymentStatusEnum.SUCCEEDED,
        subscription_id=sub.id,
        plan_id=None,
        paid_at=utcnow(),
    )
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="42"))
    result, _ = await _run_renewal(sub.id, provider)

    assert result["status"] == "renewed"
    provider.charge_saved.assert_awaited()


async def test_two_matching_plan_payments_in_the_period_skip_without_crashing(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(provider_token="tok-live", current_period_end=utcnow() + timedelta(hours=1))
    for txn in ("txn-dup-a", "txn-dup-b"):
        await create_payment(
            amount=300_000,
            status=PaymentStatusEnum.SUCCEEDED,
            subscription_id=sub.id,
            plan_id=test_billing_plan.id,
            billing_interval=BillingIntervalEnum.MONTHLY,
            provider_transaction_id=txn,
            paid_at=utcnow(),
        )
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="43"))
    result, _ = await _run_renewal(sub.id, provider)

    assert result["status"] == "skipped"
    provider.charge_saved.assert_not_awaited()


async def test_a_decline_inside_the_paid_period_schedules_a_retry_without_cutting_service(
    db_session,
    test_user,
    create_subscription,
):
    sub = await create_subscription(provider_token="tok-declined", current_period_end=utcnow() + timedelta(hours=1))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.DECLINED, error="Недостаточно средств"))
    result, _ = await _run_renewal(sub.id, provider)

    assert result["status"] == "past_due"
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed.next_retry_at is not None


async def test_an_unknown_charge_outcome_never_duns_and_leaves_the_payment_for_the_reconciler(
    db_session,
    test_user,
    create_subscription,
):
    sub = await create_subscription(provider_token="tok-timeout", current_period_end=utcnow() - timedelta(days=3))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.UNKNOWN, error="read timeout"))
    result, mock_kiq = await _run_renewal(sub.id, provider)

    assert result["status"] == "pending"
    assert result["reason"] == "charge_outcome_unknown"
    mock_kiq.assert_not_awaited()

    refreshed = (
        await db_session.execute(
            select(Subscription).options(selectinload(Subscription.plan)).where(Subscription.id == sub.id)
        )
    ).scalar_one()
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed.dunning_attempts == 0
    assert refreshed.entitlement_hold_reason == EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN
    assert refreshed.entitlement_hold_until is not None

    entitlement = await resolve_entitlement(refreshed)
    assert entitlement.admits is True
    assert entitlement.included_seconds_remaining > 0

    payment = (await db_session.execute(select(Payment).where(Payment.subscription_id == sub.id))).scalar_one()
    assert payment.status == PaymentStatusEnum.PENDING


@pytest.mark.parametrize("prior_retries", [0, len(RETRY_DELAYS_DAYS)])
async def test_an_unsupported_provider_never_cancels_or_claims_a_bank_decline(
    db_session,
    test_user,
    create_subscription,
    prior_retries,
):
    sub = await create_subscription(
        provider_token="tok-bepaid",
        payment_provider=PaymentProviderEnum.BEPAID,
        current_period_end=utcnow() - timedelta(days=3),
        credit_balance=100_000,
        retry_count=prior_retries,
    )
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.UNSUPPORTED, error="not_implemented"))
    result, mock_kiq = await _run_renewal(sub.id, provider)

    assert result["status"] == "past_due"
    body = mock_kiq.await_args.kwargs["body_text"]
    assert "отклонён" not in body
    assert "недоступно" in body
    await db_session.refresh(sub)
    assert sub.status == SubscriptionStatusEnum.PAST_DUE
    assert sub.cancelled_at is None
    assert sub.dunning_attempts == 0
    assert sub.retry_count == prior_retries + 1
    assert sub.credit_balance == 100_000
    assert sub.next_retry_at is not None
    exhausted = prior_retries == len(RETRY_DELAYS_DAYS)
    assert (sub.entitlement_hold_until is None) == exhausted
    if exhausted:
        assert sub.next_retry_at - utcnow() >= PROVIDER_OUTAGE_RECHECK - timedelta(minutes=1)
    else:
        assert sub.entitlement_hold_reason is EntitlementHoldReasonEnum.PROVIDER_RETRY


async def test_a_late_failure_for_an_older_period_does_not_dun_the_current_renewal(
    db_session,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(current_period_end=utcnow() + timedelta(hours=1))
    payment = await create_payment(
        plan_id=test_billing_plan.id,
        subscription_id=sub.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        service_period_start=sub.current_period_start,
        service_period_end=sub.current_period_end,
    )
    await db_session.commit()
    await PaymentService(db_session).process_payment_webhook(
        WebhookEvent(
            WebhookEventType.PAYMENT_FAILED,
            "old-period-failed",
            payment.amount,
            payment.currency.value,
            {"payment_id": str(payment.id)},
        ),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )
    await db_session.refresh(sub)
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.FAILED
    assert sub.status == SubscriptionStatusEnum.ACTIVE
    assert sub.dunning_attempts == 0
    assert sub.next_retry_at is None


async def test_webhook_settlement_reports_the_reserved_credit_without_debiting_again(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(
        provider_token="tok-live",
        credit_balance=0,
        current_period_end=utcnow() - timedelta(minutes=1),
    )
    period_end_before = sub.current_period_end
    payment = await create_payment(
        amount=test_billing_plan.monthly_price - 500_000,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        provider_transaction_id="txn-webhook-settled",
        provider_data={"credit_applied": 500_000},
    )
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-webhook-settled",
        amount=payment.amount,
        currency="RUB",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.credit_balance == 0
    assert refreshed.current_period_start == period_end_before
    settlement_debits = (
        (
            await db_session.execute(
                select(BalanceEntry).where(
                    BalanceEntry.subscription_id == sub.id,
                    BalanceEntry.reason == BalanceReasonEnum.RENEWAL_CHARGE,
                )
            )
        )
        .scalars()
        .all()
    )
    assert settlement_debits == []


async def test_a_card_topup_saves_no_token_so_the_no_autopay_promise_holds(
    db_session,
    test_user,
    create_subscription,
    create_payment,
):
    sub = await create_subscription()
    payment = await create_payment(amount=500_000, plan_id=None, provider_transaction_id="txn-topup-token")
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-topup-token",
        amount=payment.amount,
        currency="RUB",
        token="tok-from-topup",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.provider_token is None
    assert refreshed.credit_balance == 500_000


async def test_a_cross_provider_activation_moves_provider_and_token_together(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(
        provider_token="tok-cloudpayments",
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        current_period_end=utcnow() - timedelta(days=3),
    )
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        payment_provider=PaymentProviderEnum.BEPAID,
        provider_transaction_id="txn-bepaid-cross",
    )
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-bepaid-cross",
        amount=payment.amount,
        currency="RUB",
        token="tok-bepaid",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.BEPAID)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.payment_provider == PaymentProviderEnum.BEPAID
    assert refreshed.provider_token == "tok-bepaid"


async def test_cancelling_a_subscription_releases_the_saved_card(db_session, test_user, create_subscription):
    sub = await create_subscription(provider_token="tok-to-release")
    await db_session.commit()

    await cancel_subscription(db_session, sub, "customer cancelled")
    await db_session.commit()

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.provider_token is None


async def test_an_unknown_charge_outcome_keeps_the_reserved_credit_held(db_session, test_user, create_subscription):
    sub = await create_subscription(
        provider_token="tok-held",
        credit_balance=500_000,
        current_period_end=utcnow() - timedelta(days=3),
    )
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.UNKNOWN, error="read timeout"))
    result, _ = await _run_renewal(sub.id, provider)
    assert result["status"] == "pending"

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.credit_balance == 0

    payment = (await db_session.execute(select(Payment).where(Payment.subscription_id == sub.id))).scalar_one()
    assert payment.status == PaymentStatusEnum.PENDING
    assert (payment.provider_data or {}).get("credit_applied") == 500_000

    entries = (
        (
            await db_session.execute(
                select(BalanceEntry).where(BalanceEntry.subscription_id == sub.id).order_by(BalanceEntry.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert [(e.reason, e.delta_minor) for e in entries] == [(BalanceReasonEnum.RENEWAL_CHARGE, -500_000)]


async def test_a_reconciler_failure_refunds_the_held_credit_exactly_once(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(credit_balance=0, current_period_end=utcnow() - timedelta(minutes=1))
    payment = await create_payment(
        amount=test_billing_plan.monthly_price - 500_000,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        provider_transaction_id="txn-reconcile-fail",
        provider_data={"credit_applied": 500_000},
    )
    await db_session.commit()
    payment_id = payment.id

    await mark_payment_failed(payment_id, reason="reconcile_exhausted")
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.credit_balance == 500_000

    failed_again = (await db_session.execute(select(Payment).where(Payment.id == payment_id))).scalar_one()
    await db_session.refresh(failed_again)
    failed_again.status = PaymentStatusEnum.PENDING
    await db_session.commit()
    await mark_payment_failed(payment_id, reason="reconcile_exhausted")

    refunds = (
        (
            await db_session.execute(
                select(BalanceEntry).where(
                    BalanceEntry.subscription_id == sub.id,
                    BalanceEntry.reason == BalanceReasonEnum.RENEWAL_CHARGE_REFUND,
                )
            )
        )
        .scalars()
        .all()
    )
    assert [e.delta_minor for e in refunds] == [500_000]


async def test_a_failed_webhook_refunds_the_held_credit(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(credit_balance=0, current_period_end=utcnow() - timedelta(minutes=1))
    await create_payment(
        amount=test_billing_plan.monthly_price - 300_000,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        provider_transaction_id="txn-webhook-fail",
        provider_data={"credit_applied": 300_000},
    )
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_FAILED,
        provider_transaction_id="txn-webhook-fail",
        amount=test_billing_plan.monthly_price - 300_000,
        currency="RUB",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.credit_balance == 300_000


async def test_a_declined_renewal_is_not_recharged_before_its_scheduled_retry(
    db_session,
    test_user,
    create_subscription,
):
    sub = await create_subscription(provider_token="tok-retry-gate", current_period_end=utcnow() - timedelta(days=3))
    await db_session.commit()

    provider = _charging_provider(ChargeResult(ChargeOutcome.DECLINED, error="Недостаточно средств"))
    first, _ = await _run_renewal(sub.id, provider)
    assert first["status"] == "past_due"
    assert provider.charge_saved.await_count == 1

    second, _ = await _run_renewal(sub.id, provider)
    assert second["status"] == "skipped"
    assert second["reason"] == "retry_not_due"
    assert provider.charge_saved.await_count == 1

    payments = (await db_session.execute(select(Payment).where(Payment.subscription_id == sub.id))).scalars().all()
    assert len(payments) == 1


async def test_a_webhook_that_settles_mid_charge_does_not_double_advance(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    sub = await create_subscription(
        provider_token="tok-race",
        credit_balance=500_000,
        current_period_end=utcnow() - timedelta(days=1),
    )
    await db_session.commit()

    async def settle_then_approve(**kwargs):
        async with db_context() as db:
            await PaymentService(db).process_payment_webhook(
                WebhookEvent(
                    event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                    provider_transaction_id="race",
                    amount=kwargs["amount"],
                    currency=kwargs["currency"],
                    metadata={"payment_id": kwargs["order_id"]},
                ),
                PaymentProviderEnum.CLOUDPAYMENTS,
                skip_cross_check=True,
            )
        return ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="race")

    provider = AsyncMock()
    provider.charge_saved = AsyncMock(side_effect=settle_then_approve)
    result, _ = await _run_renewal(sub.id, provider)

    assert result["settled_by"] == "webhook"

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    invoices = (
        (await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert len(invoices) == 1
    assert refreshed.current_period_end == invoices[0].period_end


@pytest.mark.parametrize("direct_outcome", [ChargeOutcome.DECLINED, ChargeOutcome.UNKNOWN])
async def test_a_failure_callback_before_the_direct_result_advances_dunning_once(
    db_session,
    create_subscription,
    direct_outcome,
):
    sub = await create_subscription(
        provider_token="duplicate-decline",
        credit_balance=400_000,
        current_period_end=utcnow() - timedelta(days=3),
    )
    await db_session.commit()

    async def fail_before_return(**kwargs):
        async with db_context() as db:
            await PaymentService(db).process_payment_webhook(
                WebhookEvent(
                    WebhookEventType.PAYMENT_FAILED,
                    "declined-once",
                    kwargs["amount"],
                    kwargs["currency"],
                    {"payment_id": kwargs["order_id"]},
                ),
                PaymentProviderEnum.CLOUDPAYMENTS,
            )
        return ChargeResult(direct_outcome, provider_transaction_id="declined-once", error="declined")

    provider = _charging_provider(ChargeResult(direct_outcome))
    provider.charge_saved.side_effect = fail_before_return
    result, _ = await _run_renewal(sub.id, provider)
    await db_session.refresh(sub)
    assert result["status"] == "past_due"
    assert sub.dunning_attempts == 1
    assert sub.credit_balance == 400_000
    assert sub.entitlement_hold_reason is EntitlementHoldReasonEnum.CARD_RETRY
    assert sub.entitlement_hold_until == sub.next_retry_at
    payment = (await db_session.execute(select(Payment).where(Payment.subscription_id == sub.id))).scalar_one()
    assert payment.status == PaymentStatusEnum.FAILED
    assert (payment.provider_data or {})["credit_refunded"] is True


async def test_late_approval_with_spent_released_credit_does_not_block_the_next_renewal(
    db_session,
    create_subscription,
    test_billing_plan,
):
    with time_machine.travel("2027-07-20T12:00:00Z", tick=False) as clock:
        sub = await create_subscription(
            provider_token="late-approval", credit_balance=400_000, current_period_end=utcnow() - timedelta(days=3)
        )
        original_end = sub.current_period_end
        await db_session.commit()

        async def release_and_spend_before_approval(**kwargs):
            async with db_context() as db:
                await PaymentService(db).process_payment_webhook(
                    WebhookEvent(
                        WebhookEventType.PAYMENT_FAILED,
                        "late-approval",
                        kwargs["amount"],
                        kwargs["currency"],
                        {"payment_id": kwargs["order_id"]},
                    ),
                    PaymentProviderEnum.CLOUDPAYMENTS,
                )
                subscription = await db.get(Subscription, sub.id)
                await apply_balance_delta(db, subscription, -400_000, BalanceReasonEnum.CALL_CHARGE, {})
                await db.commit()
            return ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="late-approval")

        provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED))
        provider.charge_saved.side_effect = release_and_spend_before_approval
        result, _ = await _run_renewal(sub.id, provider)
        await db_session.refresh(sub)
        assert result["status"] == "wallet_credited"
        assert sub.current_period_end == original_end
        assert sub.credit_balance == test_billing_plan.monthly_price - 400_000
        first = await db_session.get(Payment, UUID(result["payment_id"]))
        assert first.wallet_credit_minor == first.received_amount
        assert first.service_period_start == original_end
        clock.move_to(sub.next_retry_at + timedelta(seconds=1))
        next_provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="new-period"))
        renewed, _ = await _run_renewal(sub.id, next_provider)
        assert renewed["status"] == "renewed"
        assert renewed["payment_id"] != result["payment_id"]
        next_provider.charge_saved.assert_awaited_once()


@pytest.mark.parametrize("direct_outcome", [ChargeOutcome.UNKNOWN, ChargeOutcome.APPROVED])
async def test_a_card_return_after_deletion_preserves_only_financial_metadata(
    db_session,
    test_user,
    create_subscription,
    direct_outcome,
):
    workspace_id = test_user.workspace_id
    sub = await create_subscription(provider_token="private-token", current_period_end=utcnow() - timedelta(days=3))
    sub_id = sub.id
    await db_session.commit()

    async def delete_before_unknown(**kwargs):
        async with db_context() as db:
            await WorkspaceService(db).delete_workspace(workspace_id)
            archive = (
                await db.execute(select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
            ).scalar_one()
            archive.obligations_resolved_at = utcnow()
            archive.resolution_reference = "earlier-review"
            await db.commit()
        return ChargeResult(direct_outcome, error="private payer@example.com timeout")

    provider = _charging_provider(ChargeResult(ChargeOutcome.UNKNOWN))
    provider.charge_saved.side_effect = delete_before_unknown
    result, _ = await _run_renewal(sub_id, provider)
    assert result["status"] == ("pending" if direct_outcome is ChargeOutcome.UNKNOWN else "financial_review")
    payment = await db_session.get(Payment, UUID(result["payment_id"]))
    if direct_outcome is ChargeOutcome.UNKNOWN:
        assert payment.provider_data == {
            PARTNER_ATTRIBUTION_CAPTURED_KEY: True,
            "credit_applied": 0,
            "credit_refunded": False,
            "unknown_outcome": True,
        }
    else:
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.reconciliation_required
        assert payment.wallet_credit_minor == 0
        assert payment.received_amount == payment.amount
    assert (
        await db_session.execute(select(Workspace.id).where(Workspace.id == workspace_id))
    ).scalar_one_or_none() is None
    assert (
        await db_session.execute(select(Subscription.id).where(Subscription.id == sub_id))
    ).scalar_one_or_none() is None
    archive = (
        await db_session.execute(select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
    ).scalar_one()
    assert archive.obligations_resolved_at is None
    assert archive.resolution_reference is None


async def test_a_full_refund_of_a_renewal_returns_the_reserved_credit(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(credit_balance=0, provider_token="tok-refund")
    payment = await create_payment(
        amount=test_billing_plan.monthly_price - 400_000,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="txn-refund-credit",
        provider_data={"credit_applied": 400_000},
        received_amount=test_billing_plan.monthly_price - 400_000,
        service_period_start=sub.current_period_start,
        service_period_end=sub.current_period_end,
    )
    sub.funding_payment_id = payment.id
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.REFUND,
        provider_transaction_id="txn-refund-credit",
        amount=payment.amount,
        currency="RUB",
        metadata={"refund_id": "refund-renewal-credit"},
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.credit_balance == 400_000


async def test_a_plan_change_is_refused_while_a_renewal_payment_is_in_flight(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    create_billing_plan,
):
    sub = await create_subscription(provider_token="tok-inflight")
    other = await create_billing_plan(slug="other-plan", monthly_price=4_990_000)
    await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        status=PaymentStatusEnum.PENDING,
        provider_transaction_id="txn-inflight",
    )
    await db_session.commit()

    with pytest.raises(RenewalPaymentPending):
        await PaymentService(db_session).change_plan(test_user.workspace_id, other.id, BillingIntervalEnum.MONTHLY)


async def test_cancel_at_period_end_actually_finalizes_when_the_period_ends(
    db_session,
    test_user,
    create_subscription,
    create_phone_number,
):
    with time_machine.travel("2027-07-20T12:00:00Z", tick=False) as clock:
        period_end = utcnow() + timedelta(hours=1)
        sub = await create_subscription(current_period_end=period_end)
        phone = await create_phone_number(
            source=PhoneNumberSourceEnum.PROVIDER_RENTED, status=PhoneNumberStatusEnum.ACTIVE
        )
        await PaymentService(db_session).cancel_subscription(test_user.workspace_id)
        await db_session.refresh(sub)
        await db_session.refresh(phone)
        assert sub.status == SubscriptionStatusEnum.ACTIVE
        assert sub.cancel_at_period_end is True
        assert phone.status == PhoneNumberStatusEnum.ACTIVE

        clock.move_to(period_end + timedelta(seconds=1))
        result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "cancelled"
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.status == SubscriptionStatusEnum.CANCELLED

    await db_session.refresh(phone)
    assert phone.status == PhoneNumberStatusEnum.RELEASED


async def test_cancel_at_period_end_stops_a_past_due_subscription_renewing(db_session, test_user, create_subscription):
    sub = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        provider_token="tok-cancelling",
        current_period_end=utcnow() + timedelta(days=2),
    )
    await PaymentService(db_session).cancel_subscription(test_user.workspace_id)

    provider = _charging_provider(ChargeResult(ChargeOutcome.APPROVED, provider_transaction_id="nope"))
    result, _ = await _run_renewal(sub.id, provider)

    assert result["reason"] == "cancel_pending_period_end"
    provider.charge_saved.assert_not_awaited()


async def test_a_cancelled_subscription_keeps_late_cash_and_released_credit_without_new_service(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(credit_balance=0, status=SubscriptionStatusEnum.CANCELLED)
    payment = await create_payment(
        amount=test_billing_plan.monthly_price - 200_000,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        provider_transaction_id="txn-stranded",
        provider_data={"credit_applied": 200_000},
    )
    await db_session.commit()
    period_end_before = sub.current_period_end

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-stranded",
        amount=payment.amount,
        currency="RUB",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    await db_session.refresh(refreshed)
    assert refreshed.credit_balance == payment.amount + 200_000
    await db_session.refresh(payment)
    assert payment.received_amount == payment.amount
    assert payment.wallet_credit_minor == payment.amount
    assert refreshed.status == SubscriptionStatusEnum.CANCELLED
    assert refreshed.current_period_end == period_end_before


async def test_interval_drift_credits_late_cash_without_overwriting_the_new_terms(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    sub = await create_subscription(credit_balance=0, current_period_end=utcnow() - timedelta(minutes=1))
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        subscription_id=sub.id,
        provider_transaction_id="txn-interval-drift",
    )
    await db_session.commit()
    period_before = (sub.current_period_start, sub.current_period_end)

    sub.billing_interval = BillingIntervalEnum.YEARLY
    await db_session.commit()

    event = WebhookEvent(
        event_type=WebhookEventType.PAYMENT_SUCCEEDED,
        provider_transaction_id="txn-interval-drift",
        amount=payment.amount,
        currency="RUB",
    )
    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    invoice = (
        await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id))
    ).scalar_one_or_none()
    assert invoice is None
    await db_session.refresh(sub)
    await db_session.refresh(payment)
    assert sub.billing_interval == BillingIntervalEnum.YEARLY
    assert (sub.current_period_start, sub.current_period_end) == period_before
    assert payment.billing_interval == BillingIntervalEnum.MONTHLY
    assert sub.credit_balance == payment.amount


async def _customer_checkout(db_session, user, plan):
    provider = AsyncMock()
    provider.create_checkout = AsyncMock(
        return_value=CheckoutResult(
            success=True,
            checkout_token="tok",
            redirect_url="https://pay",
            provider_payment_id="pp-1",
        )
    )
    with patch("src.services.payment_purchase.create_card_provider", return_value=provider):
        return await PaymentService(db_session).create_checkout(
            workspace_id=user.workspace_id,
            plan_id=plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email=user.user.email,
            success_url="https://ok",
            fail_url="https://no",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_a_past_due_customer_payment_stops_the_retry_sweep_charging_again(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    subscription = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        provider_token="tok-saved",
        current_period_end=utcnow() - timedelta(days=1),
    )
    await _customer_checkout(db_session, test_user, test_billing_plan)

    charger = _charging_provider(
        ChargeResult(
            outcome=ChargeOutcome.APPROVED,
            provider_transaction_id="tx-double",
            error=None,
        )
    )
    result, _ = await _run_renewal(subscription.id, charger)

    charger.charge_saved.assert_not_awaited()
    assert result["status"] == "skipped"


async def test_a_customer_purchase_never_names_a_subscription_it_did_not_create(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, current_period_end=utcnow() - timedelta(days=3))
    await _customer_checkout(db_session, test_user, test_billing_plan)

    payment = (
        await db_session.execute(
            select(Payment)
            .where(Payment.workspace_id == test_user.workspace_id, Payment.plan_id.isnot(None))
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
    ).scalar_one()

    assert payment.subscription_id is None


async def test_settling_a_recovery_payment_renews_rather_than_re_anchoring_the_period(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    period_end = utcnow() - timedelta(days=1)
    subscription = await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, current_period_end=period_end)
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-recovery",
    )
    await db_session.commit()

    await PaymentService(db_session).process_payment_webhook(
        WebhookEvent(
            event_type=WebhookEventType.PAYMENT_SUCCEEDED,
            provider_transaction_id="txn-recovery",
            amount=payment.amount,
            currency="RUB",
        ),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )

    invoice = (
        (await db_session.execute(select(Invoice).where(Invoice.subscription_id == subscription.id))).scalars().first()
    )
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == subscription.id))).scalar_one()
    await db_session.refresh(refreshed)

    assert invoice is not None
    assert refreshed.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed.current_period_start == period_end


async def test_a_plan_payment_that_names_no_subscription_still_stops_the_sweep(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        provider_token="tok-saved",
        current_period_end=utcnow() - timedelta(days=1),
    )
    await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=None,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    await db_session.commit()

    charger = _charging_provider(
        ChargeResult(
            outcome=ChargeOutcome.APPROVED,
            provider_transaction_id="tx-legacy",
            error=None,
        )
    )
    result, _ = await _run_renewal(subscription.id, charger)

    charger.charge_saved.assert_not_awaited()
    assert result["status"] == "skipped"


@pytest.mark.parametrize("names_subscription", [True, False])
async def test_the_payment_that_bought_this_period_does_not_block_the_next_renewal(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    names_subscription,
):
    now = utcnow()
    subscription = await create_subscription(
        provider_token="tok-saved",
        current_period_start=now - timedelta(days=30),
        current_period_end=now - timedelta(hours=1),
    )
    await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id if names_subscription else None,
        billing_interval=BillingIntervalEnum.MONTHLY,
        status=PaymentStatusEnum.SUCCEEDED,
        created_at=now - timedelta(days=20),
    )
    await db_session.commit()

    charger = _charging_provider(
        ChargeResult(
            outcome=ChargeOutcome.APPROVED,
            provider_transaction_id="tx-next",
            error=None,
        )
    )
    result, _ = await _run_renewal(subscription.id, charger)

    assert result["status"] != "skipped"


async def test_a_recovery_payment_moves_the_subscription_onto_the_plan_that_was_paid_for(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    create_billing_plan,
):
    bought = await create_billing_plan(slug="bought-plan", monthly_price=4_990_000)
    subscription = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=utcnow() - timedelta(days=1),
        cancel_at_period_end=True,
    )
    payment = await create_payment(
        amount=bought.monthly_price,
        plan_id=bought.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-switch",
    )
    await db_session.commit()

    await PaymentService(db_session).process_payment_webhook(
        WebhookEvent(
            event_type=WebhookEventType.PAYMENT_SUCCEEDED,
            provider_transaction_id="txn-switch",
            amount=payment.amount,
            currency="RUB",
        ),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == subscription.id))).scalar_one()
    await db_session.refresh(refreshed)

    assert refreshed.plan_id == bought.id
    assert refreshed.cancel_at_period_end is False
    assert refreshed.cancelled_at is None


async def test_a_failed_plan_payment_does_not_block_the_renewal(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(
        provider_token="tok-saved",
        current_period_start=utcnow() - timedelta(days=30),
        current_period_end=utcnow() - timedelta(hours=1),
    )
    await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        status=PaymentStatusEnum.FAILED,
    )
    await db_session.commit()

    charger = _charging_provider(
        ChargeResult(
            outcome=ChargeOutcome.APPROVED,
            provider_transaction_id="tx-after-fail",
            error=None,
        )
    )
    result, _ = await _run_renewal(subscription.id, charger)

    assert result["status"] != "skipped"


async def test_a_failed_renewal_webhook_leaves_the_subscription_reachable_by_the_retry_sweep(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(
        current_period_start=utcnow() - timedelta(days=32),
        current_period_end=utcnow() - timedelta(days=2),
    )
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-async-decline",
    )
    await db_session.commit()

    await PaymentService(db_session).process_payment_webhook(
        WebhookEvent(
            event_type=WebhookEventType.PAYMENT_FAILED,
            provider_transaction_id="txn-async-decline",
            amount=payment.amount,
            currency="RUB",
        ),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == subscription.id))).scalar_one()
    await db_session.refresh(refreshed)

    assert refreshed.status == SubscriptionStatusEnum.PAST_DUE
    assert refreshed.next_retry_at is not None
    assert refreshed.dunning_attempts == 1


async def test_an_already_refunded_receipt_cannot_grant_or_cancel_service(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=utcnow() - timedelta(days=1),
    )
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-refunded",
        refunded_amount=test_billing_plan.monthly_price,
    )
    await db_session.commit()
    original_period = (subscription.current_period_start, subscription.current_period_end)

    await PaymentService(db_session).process_payment_webhook(
        WebhookEvent(
            event_type=WebhookEventType.PAYMENT_SUCCEEDED,
            provider_transaction_id="txn-refunded",
            amount=payment.amount,
            currency="RUB",
        ),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )

    await db_session.refresh(payment)
    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == subscription.id))).scalar_one()
    await db_session.refresh(refreshed)

    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.received_amount == payment.amount
    assert refreshed.status == SubscriptionStatusEnum.PAST_DUE
    assert (refreshed.current_period_start, refreshed.current_period_end) == original_period
    assert refreshed.credit_balance == 0


async def test_an_unknown_charge_outcome_is_never_failed_out_by_the_reconciler(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(current_period_end=utcnow() - timedelta(days=1))
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        created_at=utcnow() - timedelta(days=2),
        provider_data={"unknown_outcome": "gateway timeout"},
    )
    await db_session.commit()
    payment_id = payment.id

    silent = AsyncMock()
    silent.get_status = AsyncMock(return_value=None)
    with patch("src.services.payment_reconciler.create_payment_provider", return_value=silent):
        stats = await PaymentReconciler().reconcile()

    db_session.expire_all()
    unresolved = (await db_session.execute(select(Payment).where(Payment.id == payment_id))).scalar_one()

    assert stats["unresolved_unknown"] == 1
    assert stats["expired_to_failed"] == 0
    assert unresolved.status == PaymentStatusEnum.PENDING


async def test_a_decline_inside_the_paid_period_does_not_cut_service(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
):
    subscription = await create_subscription(current_period_end=utcnow() + timedelta(hours=2))
    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        subscription_id=subscription.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-early-decline",
    )
    await db_session.commit()

    await PaymentService(db_session).process_payment_webhook(
        WebhookEvent(
            event_type=WebhookEventType.PAYMENT_FAILED,
            provider_transaction_id="txn-early-decline",
            amount=payment.amount,
            currency="RUB",
        ),
        PaymentProviderEnum.CLOUDPAYMENTS,
    )

    refreshed = (await db_session.execute(select(Subscription).where(Subscription.id == subscription.id))).scalar_one()
    await db_session.refresh(refreshed)

    assert refreshed.status == SubscriptionStatusEnum.ACTIVE
    assert refreshed.next_retry_at is not None


async def test_renewal_subscription_not_found():
    result = await process_subscription_renewal(str(uuid4()))
    assert result["status"] == "not_found"


async def test_renewal_not_active(create_subscription):
    sub = await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "skipped"
    assert result["reason"] == "cancelled"


async def test_cancel_at_period_end_is_held_until_the_period_actually_ends(db_session, create_subscription):
    sub = await create_subscription(cancel_at_period_end=True)

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "skipped"
    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.status == SubscriptionStatusEnum.ACTIVE  # not cancelled early


async def test_cancel_at_period_end_finalises_once_the_period_has_ended(db_session, create_subscription):
    sub = await create_subscription(cancel_at_period_end=True, current_period_end=utcnow() - timedelta(hours=1))

    result = await process_subscription_renewal(str(sub.id))

    assert result["status"] == "cancelled"
    updated = (await db_session.execute(select(Subscription).where(Subscription.id == sub.id))).scalar_one()
    assert updated.status == SubscriptionStatusEnum.CANCELLED


async def test_renewal_no_payment_method(db_session, create_subscription):
    sub = await create_subscription(current_period_end=utcnow() - timedelta(days=2))
    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "past_due"
    assert result["reason"] == "no_payment_method"

    # Verify subscription marked as past_due.
    db_result = await db_session.execute(select(Subscription).where(Subscription.id == sub.id))
    updated = db_result.scalar_one()
    assert updated.status == SubscriptionStatusEnum.PAST_DUE


async def test_renewal_idempotency_skips_duplicate(
    db_session,
    test_user,
    create_billing_plan,
    create_subscription,
    create_payment,
):
    plan = await create_billing_plan(slug="renewal-idem")
    sub = await create_subscription(plan=plan, current_period_end=utcnow() + timedelta(hours=1))

    await create_payment(
        status=PaymentStatusEnum.SUCCEEDED,
        subscription_id=sub.id,
        plan_id=plan.id,
        created_at=sub.current_period_end - timedelta(minutes=1),
    )

    result = await process_subscription_renewal(str(sub.id))
    assert result["status"] == "skipped"
    assert result["reason"] == TaskSkipReasonEnum.ALREADY_PROCESSED


OFERTA_SUSPENSION_FLOOR_DAYS = 3  # Оферта §6.7


async def _entitlement_for(db, sub_id):
    sub = (
        await db.execute(select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.id == sub_id))
    ).scalar_one()
    return sub, await resolve_entitlement(sub)


async def test_suspension_never_lands_within_three_days_of_the_debt_notice(db_session, create_subscription):
    period_end = utcnow().replace(microsecond=0) + timedelta(days=1)
    sub = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    sub.credit_balance = 0
    sub.provider_token = "tok"
    sub.current_period_end = period_end
    await db_session.commit()

    declined = _charging_provider(ChargeResult(outcome=ChargeOutcome.DECLINED, error="nope"))
    first_notice_at, blocked_at = None, None
    # Include the exhaustion pass after every scheduled retry; deriving the
    # horizon keeps this legal-floor test aligned when the ladder is tuned.
    for day in range(sum(RETRY_DELAYS_DAYS) + 2):
        at = period_end - timedelta(days=1) + timedelta(days=day)
        with time_machine.travel(at, tick=False):
            fresh, _ = await _entitlement_for(db_session, sub.id)
            if fresh.next_retry_at is None or fresh.next_retry_at <= utcnow():
                _, kiq = await _run_renewal(sub.id, declined)
                if first_notice_at is None and any(
                    c.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value for c in kiq.await_args_list
                ):
                    first_notice_at = at
            _, entitlement = await _entitlement_for(db_session, sub.id)
            if blocked_at is None and not entitlement.admits:
                blocked_at = at
        if first_notice_at and blocked_at:
            break

    assert (blocked_at - first_notice_at).days >= OFERTA_SUSPENSION_FLOOR_DAYS


async def test_the_first_decline_inside_the_paid_period_is_announced_once_and_later_rungs_stay_quiet(
    db_session,
    test_user,
    create_subscription,
):
    sub = await create_subscription(provider_token="tok-declined", current_period_end=utcnow() + timedelta(hours=1))
    await db_session.commit()
    provider = _charging_provider(ChargeResult(ChargeOutcome.DECLINED, error="Недостаточно средств"))

    first_result, first_kiq = await _run_renewal(sub.id, provider)
    await db_session.refresh(sub)
    sub.next_retry_at = utcnow() - timedelta(minutes=1)
    sub.entitlement_hold_until = utcnow() + timedelta(days=1)
    await db_session.commit()
    second_result, second_kiq = await _run_renewal(sub.id, provider)

    assert (first_result["status"], second_result["status"]) == ("past_due", "past_due")
    first_notices = [
        c for c in first_kiq.await_args_list if c.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
    ]
    second_notices = [
        c for c in second_kiq.await_args_list if c.kwargs["event"] == NotificationEventEnum.BILLING_PAST_DUE.value
    ]
    assert (len(first_notices), len(second_notices)) == (1, 0)
