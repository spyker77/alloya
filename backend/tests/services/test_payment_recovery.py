import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import uuid4

import httpx2
import orjson
import pytest
from sqlalchemy import func, select

from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PaymentRecoveryStateEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.payments.base import WebhookEventType
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.infrastructure.payments.tbank_business import TBankBusinessProvider
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, Subscription
from src.services.payment import PaymentService
from src.services.payment_errors import PaymentOutcomePending, PaymentSetupPending, PaymentStatusUnavailable
from src.services.payment_lifetime import CARD_MAX_AGE, UNKNOWN_OUTCOME_KEY, pending_can_still_settle
from src.services.payment_recovery import PAYMENT_PROGRESS_KEY, payment_recovery, payment_response, secure_payment_url
from src.utils.time_utils import utcnow

NOW = datetime(2026, 9, 10, 12, tzinfo=UTC)


def _payment(**overrides):
    data = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "amount": 10000,
        "received_amount": None,
        "refunded_amount": 0,
        "wallet_credit_minor": 0,
        "reconciliation_required": False,
        "currency": CurrencyEnum.RUB,
        "status": PaymentStatusEnum.PENDING,
        "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
        "provider_transaction_id": "hosted-order-not-transaction",
        "created_at": NOW,
    }
    return Payment(**(data | overrides))


def _cp_model(payment, status):
    return {
        "InvoiceId": str(payment.id),
        "TransactionId": 987654,
        "Status": status,
        "Amount": payment.amount / 100,
        "Currency": payment.currency.value,
    }


def _cp_provider(monkeypatch, handler):
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "test")
    monkeypatch.setattr("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", "test")
    provider = CloudPaymentsProvider(transport=httpx2.MockTransport(handler))
    monkeypatch.setattr("src.services.payment.create_card_provider", lambda _: provider)
    return provider


def test_recovery_projects_persisted_outcomes_without_exposing_provider_secrets():
    for status, data, review, expected in (
        (PaymentStatusEnum.PENDING, {}, False, PaymentRecoveryStateEnum.PROCESSING),
        (
            PaymentStatusEnum.PENDING,
            {"redirect_url": "https://orders.cloudpayments.ru/pay"},
            False,
            PaymentRecoveryStateEnum.AWAITING_PAYMENT,
        ),
        (PaymentStatusEnum.PENDING, {UNKNOWN_OUTCOME_KEY: ""}, False, PaymentRecoveryStateEnum.AWAITING_CONFIRMATION),
        (
            PaymentStatusEnum.PENDING,
            {PAYMENT_PROGRESS_KEY: WebhookEventType.PAYMENT_AUTHENTICATION_REQUIRED},
            False,
            PaymentRecoveryStateEnum.AUTHENTICATION_REQUIRED,
        ),
        (PaymentStatusEnum.SUCCEEDED, {UNKNOWN_OUTCOME_KEY: "timeout"}, False, PaymentRecoveryStateEnum.PAID),
        (PaymentStatusEnum.FAILED, {"declined": True}, False, PaymentRecoveryStateEnum.DECLINED),
        (PaymentStatusEnum.FAILED, {"error": "checkout_failed"}, False, PaymentRecoveryStateEnum.FAILED),
        (PaymentStatusEnum.SUCCEEDED, {}, True, PaymentRecoveryStateEnum.AWAITING_CONFIRMATION),
    ):
        payment = _payment(
            status=status,
            provider_data=data | {"token": "secret", "error": "raw-bank-error"},
            reconciliation_required=review,
        )
        response = payment_response(payment, NOW)
        assert response.recovery.state == expected
        assert response.recovery.can_check_status is (status == PaymentStatusEnum.PENDING and not review)
        assert "secret" not in response.model_dump_json()
        assert "raw-bank-error" not in response.model_dump_json()
        if expected != PaymentRecoveryStateEnum.AWAITING_PAYMENT:
            assert response.recovery.action_url is None


def test_recovery_links_follow_existing_lifetimes_and_channel_capabilities():
    for provider, data, days, checkable in (
        (PaymentProviderEnum.CLOUDPAYMENTS, {"redirect_url": "https://orders.cloudpayments.ru/pay"}, 1, True),
        (PaymentProviderEnum.BEPAID, {"redirect_url": "https://checkout.bepaid.by/pay"}, 1, True),
        (PaymentProviderEnum.TBANK_BUSINESS, {"pdf_url": "https://business.tbank.ru/invoice"}, 21, True),
        (PaymentProviderEnum.TBANK_BUSINESS, {"channel": "sbp_b2b", "deeplink": "https://qr.nspk.ru/qr"}, 2, True),
        (PaymentProviderEnum.TOCHKA_BUSINESS, {"channel": "sbp_b2b", "deeplink": "https://qr.nspk.ru/qr"}, 2, False),
    ):
        payment = _payment(payment_provider=provider, provider_data=data)
        assert payment_recovery(payment, NOW).action_url
        assert payment_recovery(payment, NOW).can_check_status is checkable
        assert payment_recovery(payment, NOW + timedelta(days=days, seconds=1)).action_url is None
        payment.provider_data = data | {UNKNOWN_OUTCOME_KEY: "timeout"}
        assert payment_recovery(payment, NOW).action_url is None
    for url in (
        "javascript:alert(1)",
        "http://bank.test/pay",
        "https://user:pass@bank.test/pay",
        "https://[invalid",
        None,
    ):
        assert secure_payment_url(url) is None


async def test_cloudpayments_status_uses_order_id_and_preserves_nonterminal_wire_outcomes(monkeypatch):
    payment = _payment()
    for status, expected in (
        ("AwaitingAuthentication", WebhookEventType.PAYMENT_AUTHENTICATION_REQUIRED),
        ("Authorized", WebhookEventType.PAYMENT_AUTHORIZED),
        ("Completed", WebhookEventType.PAYMENT_SUCCEEDED),
        ("Declined", WebhookEventType.PAYMENT_FAILED),
        ("Cancelled", WebhookEventType.PAYMENT_FAILED),
    ):

        def handler(status, request):
            assert request.url.path == "/payments/find"
            assert orjson.loads(request.content) == {"InvoiceId": str(payment.id)}
            model = _cp_model(payment, status) | {"JsonData": {"payment_id": "forged-id", "declined": True}}
            return httpx2.Response(200, json={"Success": True, "Model": model})

        event = await _cp_provider(monkeypatch, partial(handler, status)).get_status(str(payment.id))
        assert event.event_type == expected
        assert event.metadata["payment_id"] == str(payment.id)
        assert (event.metadata.get("declined") is True) is (status == "Declined")


async def test_bepaid_does_not_select_an_arbitrary_attempt(monkeypatch):
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "test")
    for statuses in (("failed", "successful"), ("successful", "failed"), ("failed", "pending")):

        def handler(statuses, request):
            assert request.url.path == "/v2/transactions/tracking_id/order"
            return httpx2.Response(
                200,
                json={
                    "transactions": [
                        {
                            "uid": str(i),
                            "tracking_id": "order",
                            "type": "payment",
                            "status": status,
                            "amount": 10000,
                            "currency": "BYN",
                        }
                        for i, status in enumerate(statuses)
                    ]
                },
            )

        provider = BePaidProvider(transport=httpx2.MockTransport(partial(handler, statuses)))
        event = await provider.get_status("order")
        assert event.event_type == WebhookEventType.PAYMENT_UNRESOLVED
        assert event.metadata == {"tracking_id": "order"}
        assert event.provider_transaction_id == ""


async def test_status_lookup_transport_failure_is_not_a_negative_receipt(monkeypatch):
    def handler(request):
        raise httpx2.ReadTimeout("isolated timeout")

    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "test")
    for provider in (_cp_provider(monkeypatch, handler), BePaidProvider(transport=httpx2.MockTransport(handler))):
        with pytest.raises(httpx2.ReadTimeout):
            await provider.get_status("existing-order")


@pytest.mark.parametrize("age", [timedelta(minutes=6), timedelta(hours=23), CARD_MAX_AGE + timedelta(seconds=1)])
async def test_identical_initial_checkout_reuses_the_live_attempt_until_its_existing_expiry(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    monkeypatch,
    age,
):
    now = utcnow()
    monkeypatch.setattr("src.services.payment_purchase.utcnow", lambda: now)
    prior = await create_payment(
        plan_id=test_billing_plan.id,
        amount=test_billing_plan.monthly_price,
        currency=test_billing_plan.currency,
        created_at=now - age,
        provider_transaction_id="old-hosted-order",
        provider_data={"redirect_url": "https://orders.cloudpayments.ru/old"},
    )
    await db_session.commit()
    requests = []

    def handler(request):
        assert not db_session.in_transaction()
        assert request.url.path == "/orders/create"
        requests.append(orjson.loads(request.content))
        return httpx2.Response(
            200, json={"Success": True, "Model": {"Id": "new-order", "Url": "https://orders.cloudpayments.ru/new"}}
        )

    provider = _cp_provider(monkeypatch, handler)
    monkeypatch.setattr("src.services.payment_purchase.create_card_provider", lambda _: provider)
    service = PaymentService(db_session)
    responses = [
        await service.create_checkout(
            test_user.workspace_id,
            test_billing_plan.id,
            PaymentProviderEnum.CLOUDPAYMENTS,
            "payer@example.com",
            "https://app.test/ok",
            "https://app.test/fail",
        )
        for _ in range(2)
    ]
    assert responses[0].payment_id == responses[1].payment_id
    expired = age > CARD_MAX_AGE
    assert (responses[0].payment_id != prior.id) is expired
    assert responses[0].redirect_url == (
        "https://orders.cloudpayments.ru/new" if expired else "https://orders.cloudpayments.ru/old"
    )
    assert len(requests) == int(expired)
    if expired:
        assert requests[0]["InvoiceId"] == str(responses[0].payment_id)
    assert await db_session.scalar(
        select(func.count()).select_from(Payment).where(Payment.workspace_id == test_user.workspace_id)
    ) == 1 + int(expired)


@pytest.mark.parametrize("unknown", [False, True])
async def test_retry_cannot_replace_a_live_setup_or_expired_unknown_card_attempt(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
    monkeypatch,
    unknown,
):
    prior = await create_payment(
        plan_id=test_billing_plan.id,
        amount=test_billing_plan.monthly_price,
        currency=test_billing_plan.currency,
        created_at=utcnow() - (timedelta(days=3) if unknown else timedelta(minutes=6)),
        provider_data={UNKNOWN_OUTCOME_KEY: "timeout"} if unknown else {},
    )

    def handler(request):
        pytest.fail("A retry must not create another payable order")

    provider = _cp_provider(monkeypatch, handler)
    monkeypatch.setattr("src.services.payment_purchase.create_card_provider", lambda _: provider)
    with pytest.raises(PaymentOutcomePending if unknown else PaymentSetupPending):
        await PaymentService(db_session).create_checkout(
            test_user.workspace_id,
            test_billing_plan.id,
            PaymentProviderEnum.CLOUDPAYMENTS,
            "payer@example.com",
            "https://app.test/ok",
            "https://app.test/fail",
        )
    assert prior.status == PaymentStatusEnum.PENDING
    assert (
        await db_session.scalar(
            select(func.count()).select_from(Payment).where(Payment.workspace_id == test_user.workspace_id)
        )
        == 1
    )


async def test_status_check_credits_once_and_never_creates_another_charge(
    db_session,
    create_subscription,
    create_payment,
    monkeypatch,
):
    subscription = await create_subscription()
    before = subscription.credit_balance
    payment = await create_payment(
        amount=10000,
        subscription_id=subscription.id,
        provider_transaction_id="hosted-order",
    )
    await db_session.commit()
    requests = []

    def handler(request):
        assert not db_session.in_transaction()
        requests.append(request)
        assert request.url.path == "/payments/find"
        assert orjson.loads(request.content) == {"InvoiceId": str(payment.id)}
        return httpx2.Response(200, json={"Success": True, "Model": _cp_model(payment, "Completed")})

    _cp_provider(monkeypatch, handler)
    service = PaymentService(db_session)
    for _ in range(2):
        checked = await service.check_payment_status(payment.workspace_id, payment.id)
        assert checked.status == PaymentStatusEnum.SUCCEEDED
    await db_session.refresh(subscription)
    assert subscription.credit_balance == before + payment.amount
    assert len(requests) == 1
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(BalanceEntry)
            .where(
                BalanceEntry.workspace_id == payment.workspace_id,
                BalanceEntry.reason == BalanceReasonEnum.TOPUP,
            )
        )
        == 1
    )


@pytest.mark.parametrize("lookup_status", ["Declined", "Authorized"])
@pytest.mark.parametrize("webhook_first", [False, True])
async def test_independent_webhook_and_lookup_settle_without_regression(
    committed_billing_world,
    monkeypatch,
    lookup_status,
    webhook_first,
):
    world = committed_billing_world
    async with async_session_maker() as setup:
        subscription = await setup.get(Subscription, world.subscription_id)
        before = subscription.credit_balance
        payment = Payment(
            workspace_id=world.workspace_id,
            subscription_id=world.subscription_id,
            amount=10000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.PENDING,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id="hosted-order",
        )
        setup.add(payment)
        await setup.commit()
    payment_id, workspace_id, subscription_id = payment.id, payment.workspace_id, subscription.id
    lookup_started, release_lookup = asyncio.Event(), asyncio.Event()

    async def handler(request):
        assert request.url.path == "/payments/find"
        lookup_started.set()
        await release_lookup.wait()
        return httpx2.Response(200, json={"Success": True, "Model": _cp_model(payment, lookup_status)})

    _cp_provider(monkeypatch, handler)
    async with async_session_maker() as checking, async_session_maker() as notifying:
        checking_pid = await checking.scalar(select(func.pg_backend_pid()))
        notifying_pid = await notifying.scalar(select(func.pg_backend_pid()))
        assert checking_pid != notifying_pid
        assert (await checking.get(Payment, payment_id)).status == PaymentStatusEnum.PENDING
        assert (await notifying.get(Payment, payment_id)).status == PaymentStatusEnum.PENDING
        await checking.commit()
        await notifying.commit()
        task = asyncio.create_task(PaymentService(checking).check_payment_status(workspace_id, payment_id))
        try:
            await asyncio.wait_for(lookup_started.wait(), 5)
            assert not checking.in_transaction()
            paid = CloudPaymentsProvider._parse_transaction_model(_cp_model(payment, "Completed"))
            if not webhook_first:
                release_lookup.set()
                checked = await asyncio.wait_for(task, 5)
                expected = PaymentStatusEnum.FAILED if lookup_status == "Declined" else PaymentStatusEnum.PENDING
                assert checked.status == expected
            await asyncio.wait_for(PaymentService(notifying).process_payment_webhook(paid, payment.payment_provider), 5)
        finally:
            release_lookup.set()
            await asyncio.wait_for(task, 5)
    async with async_session_maker() as reading:
        settled = await reading.get(Payment, payment_id)
        current = await reading.get(Subscription, subscription_id)
        assert settled.status == PaymentStatusEnum.SUCCEEDED
        assert current.credit_balance == before + settled.amount
        assert payment_recovery(settled, utcnow()).state == PaymentRecoveryStateEnum.PAID
        entries = list(
            (await reading.scalars(select(BalanceEntry).where(BalanceEntry.workspace_id == workspace_id))).all()
        )
        assert sorted(entry.delta_minor for entry in entries) == sorted([before, payment.amount])


async def test_check_rejects_cross_workspace_result_and_missing_payment(
    db_session,
    create_payment,
    create_test_user,
    monkeypatch,
):
    payment = await create_payment()
    other = await create_payment(owner=await create_test_user(), provider_transaction_id="987654")
    await db_session.commit()
    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(200, json={"Success": True, "Model": _cp_model(payment, "Declined")})

    _cp_provider(monkeypatch, handler)
    service = PaymentService(db_session)
    assert await service.check_payment_status(payment.workspace_id, other.id) is None
    assert requests == []
    payment_id, other_id, workspace_id = payment.id, other.id, payment.workspace_id
    with pytest.raises(PaymentStatusUnavailable):
        await service.check_payment_status(workspace_id, payment_id)
    for identity in (payment_id, other_id):
        assert (await db_session.get(Payment, identity)).status == PaymentStatusEnum.PENDING


async def test_authentication_and_authorization_block_new_purchases_without_granting_service(
    db_session,
    create_subscription,
    create_payment,
    test_billing_plan,
):
    subscription = await create_subscription()
    payment = await create_payment(amount=10000, subscription_id=subscription.id)
    before = subscription.credit_balance
    service = PaymentService(db_session)
    for status in ("AwaitingAuthentication", "Authorized", "AwaitingAuthentication"):
        event = CloudPaymentsProvider._parse_transaction_model(_cp_model(payment, status))
        await service.process_payment_webhook(event, payment.payment_provider)
        await db_session.refresh(payment)
        await db_session.refresh(subscription)
        assert payment.status == PaymentStatusEnum.PENDING
        assert subscription.credit_balance == before
        assert await service.has_unresolved_card_payment(payment.workspace_id)
        with pytest.raises(PaymentOutcomePending):
            await service.create_checkout(
                payment.workspace_id,
                test_billing_plan.id,
                payment.payment_provider,
                "test@example.com",
                "https://app.test/success",
                "https://app.test/fail",
            )
        with pytest.raises(PaymentOutcomePending):
            await service.create_topup(
                payment.workspace_id,
                10000,
                payment.payment_provider,
                "test@example.com",
                "https://app.test/success",
                "https://app.test/fail",
            )
    assert payment.provider_data[PAYMENT_PROGRESS_KEY] == WebhookEventType.PAYMENT_AUTHORIZED
    assert payment_recovery(payment, utcnow()).action_url is None


@pytest.mark.parametrize("statuses", [("failed", "successful"), ("incomplete",)])
async def test_unresolved_bepaid_attempts_remain_pending_beyond_normal_expiry(
    db_session,
    create_payment,
    monkeypatch,
    statuses,
):
    payment = await create_payment(
        payment_provider=PaymentProviderEnum.BEPAID,
        created_at=utcnow() - timedelta(days=3),
    )
    await db_session.commit()
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SHOP_ID", "test")
    monkeypatch.setattr("src.infrastructure.payments.bepaid.CONFIG.BEPAID_SECRET_KEY", "test")

    def handler(request):
        assert request.url.path == f"/v2/transactions/tracking_id/{payment.id}"
        return httpx2.Response(
            200,
            json=[
                {
                    "uid": str(index),
                    "status": status,
                    "tracking_id": str(payment.id),
                    "type": "payment",
                    "amount": payment.amount,
                    "currency": payment.currency.value,
                }
                for index, status in enumerate(statuses, 1)
            ],
        )

    provider = BePaidProvider(transport=httpx2.MockTransport(handler))
    monkeypatch.setattr("src.services.payment.create_card_provider", lambda _: provider)
    checked = await PaymentService(db_session).check_payment_status(payment.workspace_id, payment.id)
    assert checked.status == PaymentStatusEnum.PENDING
    assert checked.provider_data[UNKNOWN_OUTCOME_KEY] == WebhookEventType.PAYMENT_UNRESOLVED
    assert payment_recovery(checked, utcnow()).state == PaymentRecoveryStateEnum.AWAITING_CONFIRMATION
    assert (
        await db_session.scalar(select(Payment.id).where(Payment.id == payment.id, pending_can_still_settle(utcnow())))
        == payment.id
    )


@pytest.mark.parametrize("paid_first", [False, True])
async def test_cancelled_card_attempt_cannot_credit_or_reverse_a_paid_wallet(
    db_session,
    create_subscription,
    create_payment,
    paid_first,
):
    subscription = await create_subscription()
    before = subscription.credit_balance
    payment = await create_payment(amount=10000, subscription_id=subscription.id)
    service = PaymentService(db_session)
    for status in ("Completed", "Cancelled", "Cancelled") if paid_first else ("Authorized", "Cancelled", "Cancelled"):
        event = CloudPaymentsProvider._parse_notification(_cp_model(payment, status))
        await service.process_payment_webhook(event, payment.payment_provider)
    await db_session.refresh(payment)
    await db_session.refresh(subscription)
    assert payment.status == (PaymentStatusEnum.SUCCEEDED if paid_first else PaymentStatusEnum.FAILED)
    assert subscription.credit_balance == before + (payment.amount if paid_first else 0)
    assert not await service.has_unresolved_card_payment(payment.workspace_id)
    entries = list(
        (await db_session.scalars(select(BalanceEntry).where(BalanceEntry.workspace_id == payment.workspace_id))).all()
    )
    assert [entry.delta_minor for entry in entries] == ([payment.amount] if paid_first else [])


@pytest.mark.parametrize(
    "channel, expected_path, bank_status",
    [
        ("invoice", "/v1/openapi/invoice/bank-document/info", "SUBMITTED"),
        ("sbp_b2b", "/v1/b2b/qr/bank-document/info", "Ready"),
    ],
)
async def test_manual_wire_check_preserves_invoice_vs_qr_and_does_not_treat_ready_as_card_authorization(
    db_session,
    create_payment,
    monkeypatch,
    channel,
    expected_path,
    bank_status,
):
    payment = await create_payment(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        provider_transaction_id="bank-document",
        provider_data={"channel": channel},
    )
    await db_session.commit()
    monkeypatch.setattr(
        "src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_BASE_URL", "https://bank.test"
    )
    monkeypatch.setattr("src.infrastructure.payments.tbank_business.CONFIG.TBANK_BUSINESS_API_TOKEN", "test")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == expected_path
        assert not db_session.in_transaction()
        return httpx2.Response(200, json={"status": bank_status})

    provider = TBankBusinessProvider(transport=httpx2.MockTransport(handler))
    monkeypatch.setattr("src.services.payment.create_wire_provider", lambda _: provider)
    checked = await PaymentService(db_session).check_payment_status(payment.workspace_id, payment.id)
    assert len(requests) == 1
    assert checked.status == PaymentStatusEnum.PENDING
    assert checked.provider_data == {"channel": channel}


async def test_failed_lookup_preserves_pending_payment_and_reports_retryable_check_error(
    db_session,
    create_payment,
    monkeypatch,
):
    payment = await create_payment(provider_data={UNKNOWN_OUTCOME_KEY: "charge-timeout"})
    await db_session.commit()

    def handler(request):
        assert request.url.path == "/payments/find"
        raise httpx2.ReadTimeout("isolated timeout")

    _cp_provider(monkeypatch, handler)
    service = PaymentService(db_session)
    with pytest.raises(PaymentStatusUnavailable):
        await service.check_payment_status(payment.workspace_id, payment.id)
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.provider_data == {UNKNOWN_OUTCOME_KEY: "charge-timeout"}
