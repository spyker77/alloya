from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
import time_machine
from pydantic import ValidationError
from sqlalchemy import delete, func, select

from src.enums.billing import (
    EntitlementHoldReasonEnum,
    InvoiceStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum, WorkspaceRoleEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.infrastructure.payments.base import CardProvider, CheckoutResult
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.billing import Invoice, Payment, Subscription
from src.models.phone_number import PhoneNumber
from src.schemas.billing import BillingOverviewResponse
from src.services.payment import PaymentService
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY
from src.utils.time_utils import utcnow


@pytest.mark.parametrize(
    "field",
    [
        "included_seconds_remaining",
        "can_change_plan",
        "can_cancel_scheduled_change",
        "can_subscribe",
        "can_topup",
        "can_cancel",
        "can_resume",
        "usage_cycle_end",
        "cancel_is_immediate",
        "numbers_released_by_cancel",
    ],
)
async def test_billing_overview_requires_explicit_policy(test_client, auth_headers, field):
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    BillingOverviewResponse.model_validate(data)
    del data[field]
    with pytest.raises(ValidationError) as caught:
        BillingOverviewResponse.model_validate(data)
    assert caught.value.errors()[0]["loc"] == (field,)


async def test_list_plans_returns_active(test_client, create_billing_plan, auth_headers):
    plan = await create_billing_plan()
    response = await test_client.get("/billing/plans", headers=auth_headers)
    assert response.status_code == 200
    plans = response.json()
    assert len(plans) >= 1
    assert any(p["slug"] == plan.slug for p in plans)


async def test_list_plans_excludes_inactive(test_client, db_session, auth_headers, create_billing_plan):
    inactive = await create_billing_plan(
        name="Hidden",
        slug=f"hidden-{uuid4().hex[:8]}",
        tier="oasis",
        monthly_price=9_900_000,
        is_active=False,
    )

    response = await test_client.get("/billing/plans", headers=auth_headers)
    assert response.status_code == 200
    slugs = [p["slug"] for p in response.json()]
    assert inactive.slug not in slugs


async def test_get_subscription_active(test_client, auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.get("/billing/subscription", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "active"
    assert data["plan"]["tier"] == "sprout"


@pytest.mark.parametrize(
    ("provider", "balance", "applied"),
    [
        (PaymentProviderEnum.TOCHKA_BUSINESS, 30_000, 0),
        (PaymentProviderEnum.TOCHKA_BUSINESS, 95_000, 90_000),
        (PaymentProviderEnum.CLOUDPAYMENTS, 30_000, 30_000),
    ],
)
async def test_renewal_overview_preserves_wallet_and_payment_policy(
    test_client,
    auth_headers,
    db_session,
    create_billing_plan,
    create_subscription,
    provider,
    balance,
    applied,
):
    plan = await create_billing_plan(monthly_price=90_000)
    subscription = await create_subscription(plan=plan, payment_provider=provider, credit_balance=balance)

    response = await test_client.get("/billing/overview", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["renewal_price_minor"] == 90_000
    assert response.json()["renewal_credit_minor"] == applied
    await db_session.refresh(subscription)
    assert subscription.credit_balance == balance
    payments = await db_session.scalar(
        select(func.count()).select_from(Payment).where(Payment.workspace_id == subscription.workspace_id)
    )
    assert payments == 0


async def test_get_subscription_fresh_signup_returns_trial(test_client, auth_headers):
    response = await test_client.get("/billing/subscription", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data is not None
    assert data["status"] == "trialing"
    assert data["plan"]["slug"] == "trial"


async def test_get_subscription_none_when_row_deleted(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.get("/billing/subscription", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() is None


async def test_cancel_at_period_end(test_client, auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.post("/billing/cancel", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["cancel_at_period_end"] is True
    assert data["status"] == "active"


async def test_cancel_no_subscription(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.post("/billing/cancel", headers=auth_headers)
    assert response.status_code == 404


async def test_cancel_trialing_subscription_does_not_schedule_a_paid_cancellation(test_client, auth_headers):
    response = await test_client.post("/billing/cancel", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["cancel_at_period_end"] is False


async def test_cancel_requires_owner(test_client, create_auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post("/billing/cancel", headers=member_headers)
    assert response.status_code == 403


async def test_list_payments(test_client, auth_headers, create_payment):
    await create_payment(
        amount=2_990_000,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="txn-api-test-1",
        description="Tree plan",
        paid_at=utcnow(),
    )
    response = await test_client.get("/billing/payments", headers=auth_headers)
    assert response.status_code == 200
    payments = response.json()
    assert len(payments) >= 1
    assert payments[0]["provider_transaction_id"] == "txn-api-test-1"


async def test_list_payments_empty(test_client, auth_headers):
    response = await test_client.get("/billing/payments", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == []


async def test_payment_status_check_is_owner_scoped_and_does_not_spend(
    test_client,
    auth_headers,
    create_auth_headers,
    create_payment,
    create_test_user,
):
    payment = await create_payment(status=PaymentStatusEnum.SUCCEEDED, provider_data={"token": "private-card-token"})
    foreign = await create_payment(owner=await create_test_user())
    with (
        patch("src.api.billing.RateLimiter.acquire", new=AsyncMock(return_value=(True, 0))),
        patch("src.services.payment.create_card_provider") as provider,
    ):
        response = await test_client.post(f"/billing/payments/{payment.id}/check-status", headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["recovery"] == {
            "state": "paid",
            "can_check_status": False,
            "action": None,
            "action_url": None,
        }
        assert "private-card-token" not in response.text
        response = await test_client.post(f"/billing/payments/{foreign.id}/check-status", headers=auth_headers)
        assert response.status_code == 404
        provider.assert_not_called()
    member = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(f"/billing/payments/{payment.id}/check-status", headers=member)
    assert response.status_code == 403


async def test_payment_status_check_is_rate_limited(test_client, auth_headers, create_payment):
    payment = await create_payment()
    with (
        patch("src.api.billing.RateLimiter.acquire", new=AsyncMock(return_value=(False, 2.1))),
        patch("src.services.payment.create_card_provider") as provider,
    ):
        response = await test_client.post(f"/billing/payments/{payment.id}/check-status", headers=auth_headers)
        assert response.status_code == 429
        assert response.headers["Retry-After"] == "3"
        provider.assert_not_called()


@pytest.mark.parametrize("kind", ["unknown", "renewal"])
async def test_overview_exposes_the_real_blocker_beyond_recent_history_and_clears_it_after_settlement(
    db_session,
    test_client,
    auth_headers,
    create_subscription,
    create_payment,
    create_test_user,
    kind,
):
    now = utcnow()
    subscription = await create_subscription(current_period_start=now - timedelta(days=5))
    blocker = await create_payment(
        subscription_id=subscription.id,
        plan_id=subscription.plan_id if kind == "renewal" else None,
        created_at=now - timedelta(hours=2),
        provider_data={UNKNOWN_OUTCOME_KEY: "lookup_timeout", "token": "never_expose"} if kind == "unknown" else {},
    )
    for index in range(10):
        await create_payment(status=PaymentStatusEnum.FAILED, created_at=now - timedelta(minutes=index))
    await create_payment(owner=await create_test_user(), provider_data={UNKNOWN_OUTCOME_KEY: "foreign"})
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert len(data["recent_payments"]) == 10
    assert str(blocker.id) not in {payment["id"] for payment in data["recent_payments"]}
    assert data["blocking_payment"]["id"] == str(blocker.id)
    assert data["blocking_payment"]["recovery"]["can_check_status"]
    assert data["can_subscribe"] is False
    assert data["can_topup"] is (kind == "renewal")
    assert "never_expose" not in response.text
    event = CloudPaymentsProvider._parse_notification(
        {
            "InvoiceId": str(blocker.id),
            "TransactionId": 765432,
            "Amount": blocker.amount / 100,
            "Currency": blocker.currency.value,
            "Status": "Cancelled",
        }
    )
    await PaymentService(db_session).process_payment_webhook(event, blocker.payment_provider)
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["blocking_payment"] is None
    assert response.json()["can_topup"] is True


async def test_overview_reports_retry_clock_and_implemented_autopay_capability(
    test_client,
    auth_headers,
    create_subscription,
    db_session,
):
    retry_at = utcnow() + timedelta(hours=3)
    subscription = await create_subscription(
        payment_provider=PaymentProviderEnum.BEPAID,
        provider_token="saved-but-not-chargeable",
        next_retry_at=retry_at,
    )
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    assert datetime.fromisoformat(response.json()["subscription"]["next_retry_at"]) == retry_at
    assert response.json()["autopay_enabled"] is False
    subscription.payment_provider = PaymentProviderEnum.CLOUDPAYMENTS
    await db_session.flush()
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.json()["autopay_enabled"] is True


async def test_overview_with_data(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    create_payment,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    await create_payment(
        amount=2_990_000,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="txn-api-test-1",
        description="Tree plan",
        paid_at=utcnow(),
    )

    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()

    assert data["subscription"] is not None
    assert data["subscription"]["status"] == "active"
    assert len(data["recent_payments"]) >= 1


async def test_overview_fresh_signup_returns_trial(test_client, auth_headers):
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()

    assert data["subscription"] is not None
    assert data["subscription"]["status"] == "trialing"
    assert data["trial"] is not None
    assert data["trial"]["plan_name"] == "Trial"
    assert data["trial"]["at_cap"] is False
    assert data["trial"]["used_minutes"] == 0
    assert data["trial"]["remaining_minutes"] == data["trial"]["included_minutes"]
    assert data["recent_payments"] == []


async def test_overview_requires_owner(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.get("/billing/overview", headers=member_headers)
    assert response.status_code == 403


@pytest.mark.parametrize(
    "state,paid_hours,retry_hours,hold_hours,hold_reason,capped,remaining,admitted",
    [
        (SubscriptionStatusEnum.ACTIVE, 24, None, None, None, False, 59_400, True),
        (SubscriptionStatusEnum.ACTIVE, -48, None, None, None, False, 0, False),
        (SubscriptionStatusEnum.ACTIVE, -12, None, None, None, False, 59_400, True),
        (SubscriptionStatusEnum.PAST_DUE, -48, 24, 24, EntitlementHoldReasonEnum.CARD_RETRY, False, 59_400, True),
        (SubscriptionStatusEnum.PAST_DUE, -48, 24, None, None, False, 0, False),
        (
            SubscriptionStatusEnum.ACTIVE,
            -48,
            None,
            24,
            EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN,
            False,
            59_400,
            True,
        ),
        (
            SubscriptionStatusEnum.ACTIVE,
            -48,
            None,
            -1,
            EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN,
            False,
            0,
            False,
        ),
        (SubscriptionStatusEnum.ACTIVE, 24, None, None, None, True, 59_400, False),
        (SubscriptionStatusEnum.CANCELLED, 24, None, None, None, False, 0, False),
    ],
)
async def test_overview_reports_entitled_minutes_independently_of_call_admission(
    test_client,
    auth_headers_for,
    test_user,
    db_session,
    create_subscription,
    state,
    paid_hours,
    retry_hours,
    hold_hours,
    hold_reason,
    capped,
    remaining,
    admitted,
):
    now = datetime(2027, 9, 15, 12, tzinfo=UTC)
    with time_machine.travel(now, tick=False):
        await create_subscription(
            status=state,
            current_period_start=datetime(2027, 9, 1, tzinfo=UTC),
            current_period_end=now + timedelta(hours=paid_hours),
            billing_anchor_day=1,
            usage_anchor_day=1,
            usage_cycle_start=datetime(2027, 9, 1, tzinfo=UTC),
            cycle_bundle_seconds_used=600,
            cycle_debit_minor=1_000 if capped else 0,
            spend_cap=1_000 if capped else None,
            credit_balance=0,
            next_retry_at=now + timedelta(hours=retry_hours) if retry_hours is not None else None,
            entitlement_hold_until=now + timedelta(hours=hold_hours) if hold_hours is not None else None,
            entitlement_hold_reason=hold_reason,
        )
        await db_session.commit()
        response = await test_client.get("/billing/overview", headers=auth_headers_for(test_user))
    assert response.status_code == 200
    assert response.json()["included_seconds_remaining"] == remaining
    assert response.json()["calls_admitted"] is admitted


@pytest.mark.parametrize(
    "status,paid_days,cancelling,pending,actions",
    [
        (SubscriptionStatusEnum.ACTIVE, 10, False, False, (True, False, True, False)),
        (SubscriptionStatusEnum.ACTIVE, 10, True, False, (True, False, False, True)),
        (SubscriptionStatusEnum.ACTIVE, 10, False, True, (False, False, True, False)),
        (SubscriptionStatusEnum.ACTIVE, -1, False, False, (False, True, True, False)),
        (SubscriptionStatusEnum.PAST_DUE, -1, False, False, (False, True, True, False)),
        (SubscriptionStatusEnum.PAST_DUE, -1, False, True, (False, False, True, False)),
        (SubscriptionStatusEnum.PAST_DUE, 10, False, False, (False, False, True, False)),
        (SubscriptionStatusEnum.CANCELLED, -1, False, False, (False, True, False, False)),
    ],
)
async def test_overview_actions_and_plan_preview_follow_paid_coverage_not_access_grace(
    test_client,
    auth_headers,
    db_session,
    create_subscription,
    create_payment,
    create_billing_plan,
    status,
    paid_days,
    cancelling,
    pending,
    actions,
):
    sub = await create_subscription(
        status=status,
        current_period_end=utcnow() + timedelta(days=paid_days),
        next_retry_at=utcnow() + timedelta(days=14),
        entitlement_hold_until=utcnow() + timedelta(days=14),
        entitlement_hold_reason=EntitlementHoldReasonEnum.CARD_RETRY,
        cancel_at_period_end=cancelling,
    )
    if pending:
        await create_payment(
            subscription_id=sub.id,
            plan_id=sub.plan_id,
        )
    target = await create_billing_plan()
    await db_session.commit()

    overview = await test_client.get("/billing/overview", headers=auth_headers)
    assert overview.status_code == 200
    data = overview.json()
    keys = ("can_change_plan", "can_subscribe", "can_cancel", "can_resume")
    assert tuple(data[key] for key in keys) == actions
    preview = await test_client.post(
        "/billing/change-plan/preview",
        headers=auth_headers,
        json={"new_plan_id": str(target.id)},
    )
    assert preview.status_code == (200 if actions[0] else 400)


async def test_the_overview_foretells_what_a_cancellation_does_when_the_paid_time_is_over(
    test_client,
    auth_headers,
    db_session,
    create_subscription,
    create_phone_number,
):
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=utcnow() - timedelta(days=2),
        next_retry_at=utcnow() + timedelta(days=5),
        entitlement_hold_until=utcnow() + timedelta(days=5),
        entitlement_hold_reason=EntitlementHoldReasonEnum.CARD_RETRY,
    )
    for number, status in (
        ("+74950000811", PhoneNumberStatusEnum.SUSPENDED),
        ("+74950000812", PhoneNumberStatusEnum.ACTIVE),
    ):
        await create_phone_number(
            phone_number=number,
            source=PhoneNumberSourceEnum.PROVIDER_RENTED,
            status=status,
            sip_provider_resource_id=f"exolve-{number[-3:]}",
        )
    await db_session.commit()

    foretold = (await test_client.get("/billing/overview", headers=auth_headers)).json()
    cancelled = await test_client.post("/billing/cancel", headers=auth_headers)
    released = (
        await db_session.execute(select(func.count()).where(PhoneNumber.status == PhoneNumberStatusEnum.POOLED))
    ).scalar_one()

    assert cancelled.status_code == 200
    assert (foretold["cancel_is_immediate"], foretold["numbers_released_by_cancel"]) == (
        cancelled.json()["status"] == SubscriptionStatusEnum.CANCELLED.value,
        released,
    )
    assert released == 2


async def test_subscribe_success(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()

    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_subscribe_test",
        redirect_url="https://pay.example.com/tok_subscribe_test",
        provider_payment_id="prov_sub_1",
    )
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        response = await test_client.post(
            "/billing/subscribe",
            json={
                "plan_id": str(plan.id),
                "payment_provider": "cloudpayments",
                "success_url": "https://app.alloya.ru/billing/success",
                "fail_url": "https://app.alloya.ru/billing/fail",
            },
            headers=auth_headers,
        )

    assert response.status_code == 201
    data = response.json()
    assert data["checkout_token"] == "tok_subscribe_test"
    assert data["redirect_url"] == "https://pay.example.com/tok_subscribe_test"
    assert data["payment_id"] is not None


async def test_subscribe_requires_owner(test_client, create_auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(plan.id),
            "payment_provider": "cloudpayments",
            "success_url": "https://example.com/ok",
            "fail_url": "https://example.com/fail",
        },
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_subscribe_plan_not_found(test_client, auth_headers):
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(uuid4()),
            "payment_provider": "cloudpayments",
            "success_url": "https://example.com/ok",
            "fail_url": "https://example.com/fail",
        },
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_subscribe_rejects_http_url(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(plan.id),
            "payment_provider": "cloudpayments",
            "success_url": "http://example.com/ok",
            "fail_url": "https://example.com/fail",
        },
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_subscribe_rejects_javascript_url(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(plan.id),
            "payment_provider": "cloudpayments",
            "success_url": "javascript:alert(1)",
            "fail_url": "https://example.com/fail",
        },
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_topup_success(test_client, auth_headers, create_subscription):
    await create_subscription()
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(
        return_value=CheckoutResult(
            success=True,
            checkout_token="tok_topup",
            redirect_url="https://pay.example.com/tok_topup",
            provider_payment_id="prov_topup_1",
        )
    )
    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        response = await test_client.post(
            "/billing/topup",
            json={
                "amount": 100_000,
                "payment_provider": "cloudpayments",
                "success_url": "https://app.alloya.ru/topup/ok",
                "fail_url": "https://app.alloya.ru/topup/fail",
            },
            headers=auth_headers,
        )

    assert response.status_code == 201
    body = response.json()
    assert body["checkout_token"] == "tok_topup"


@pytest.mark.parametrize(
    "field,value,expected_status",
    [
        ("amount", 5_000, 422),
        ("success_url", "http://example.com/ok", 422),
        ("fail_url", "javascript:alert(1)", 422),
    ],
    ids=["amount-too-low", "http-success-url", "javascript-fail-url"],
)
async def test_topup_validation_rejects_bad_inputs(test_client, auth_headers, field, value, expected_status):
    payload = {
        "amount": 100_000,
        "payment_provider": "cloudpayments",
        "success_url": "https://app.alloya.ru/topup/ok",
        "fail_url": "https://app.alloya.ru/topup/fail",
    }
    payload[field] = value
    response = await test_client.post("/billing/topup", json=payload, headers=auth_headers)
    assert response.status_code == expected_status


async def test_topup_requires_owner(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/topup",
        json={
            "amount": 100_000,
            "payment_provider": "cloudpayments",
            "success_url": "https://app.alloya.ru/topup/ok",
            "fail_url": "https://app.alloya.ru/topup/fail",
        },
        headers=member_headers,
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    "spend_cap",
    [100_000, None],
    ids=["positive", "null-removes-cap"],
)
async def test_set_spend_cap_persists(test_client, auth_headers, create_billing_plan, create_subscription, spend_cap):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.put("/billing/spend-cap", json={"spend_cap": spend_cap}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["spend_cap"] == spend_cap


async def test_set_spend_cap_404_when_no_subscription(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.put("/billing/spend-cap", json={"spend_cap": 50_000}, headers=auth_headers)
    assert response.status_code == 404


@pytest.mark.parametrize("bad_cap", [-1, 0], ids=["negative", "zero-is-a-lockout-not-a-limit"])
async def test_set_spend_cap_rejects_below_one(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    bad_cap,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.put("/billing/spend-cap", json={"spend_cap": bad_cap}, headers=auth_headers)
    assert response.status_code == 422


async def test_change_plan_400_when_no_active_subscription(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(plan.id)},
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_change_plan_400_when_target_plan_missing(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(uuid4())},
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_change_plan_requires_owner(test_client, create_auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(plan.id)},
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_change_plan_upgrade_debits_balance(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="api-up-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="api-up-new", monthly_price=200_000)
    await create_subscription(plan=old_plan, credit_balance=10_000_000)

    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(new_plan.id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["amount_charged"] > 0
    assert body["subscription"]["plan_id"] == str(new_plan.id)
    assert body["subscription"]["credit_balance"] == 10_000_000 - body["amount_charged"]


async def test_change_plan_downgrade_is_scheduled_and_surfaced_on_the_overview(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="api-down-old", monthly_price=200_000)
    new_plan = await create_billing_plan(slug="api-down-new", monthly_price=100_000)
    sub = await create_subscription(plan=old_plan, credit_balance=150_000)

    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(new_plan.id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["invoice"] is None
    assert body["amount_charged"] == 0
    assert body["scheduled_change"]["plan"]["id"] == str(new_plan.id)
    assert body["subscription"]["plan_id"] == str(old_plan.id)
    assert body["subscription"]["credit_balance"] == 150_000

    overview = (await test_client.get("/billing/overview", headers=auth_headers)).json()
    assert overview["scheduled_change"]["plan"]["id"] == str(new_plan.id)
    assert overview["scheduled_change"]["applies_at"].startswith(
        sub.current_period_end.isoformat()[:19].replace(" ", "T")
    )
    assert overview["renewal_price_minor"] == new_plan.monthly_price
    assert overview["renewal_credit_minor"] == new_plan.monthly_price

    cancelled = await test_client.post("/billing/change-plan/cancel-scheduled", headers=auth_headers)
    assert cancelled.status_code == 200

    overview = (await test_client.get("/billing/overview", headers=auth_headers)).json()
    assert overview["scheduled_change"] is None
    assert overview["renewal_price_minor"] == old_plan.monthly_price
    assert overview["renewal_credit_minor"] == 150_000

    again = await test_client.post("/billing/change-plan/cancel-scheduled", headers=auth_headers)
    assert again.status_code == 400


async def test_change_plan_upgrade_insufficient_balance_400(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="api-up-short-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="api-up-short-new", monthly_price=200_000)
    await create_subscription(plan=old_plan, credit_balance=0)

    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(new_plan.id)},
        headers=auth_headers,
    )
    assert response.status_code == 400
    assert "Недостаточно средств" in response.json()["error"]["message"]


async def test_preview_change_plan_upgrade_shows_debit(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="pv-up-old", monthly_price=100_000)
    new_plan = await create_billing_plan(slug="pv-up-new", monthly_price=200_000)
    await create_subscription(plan=old_plan, credit_balance=10_000_000)

    response = await test_client.post(
        "/billing/change-plan/preview",
        json={"new_plan_id": str(new_plan.id)},
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["direction"] == "upgrade"
    assert body["net_charge"] > 0
    assert body["net_credit"] == 0
    assert body["requires_topup"] is False


async def test_preview_change_plan_downgrade_moves_no_money(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    old_plan = await create_billing_plan(slug="pv-dn-old", monthly_price=200_000)
    new_plan = await create_billing_plan(slug="pv-dn-new", monthly_price=100_000)
    await create_subscription(plan=old_plan, credit_balance=0)

    response = await test_client.post(
        "/billing/change-plan/preview",
        json={"new_plan_id": str(new_plan.id)},
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["direction"] == "downgrade"
    assert body["net_credit"] == 0
    assert body["net_charge"] == 0


async def test_preview_change_plan_requires_owner(test_client, create_auth_headers, create_billing_plan):
    plan = await create_billing_plan(slug="pv-owner")
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/change-plan/preview",
        json={"new_plan_id": str(plan.id)},
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_preview_change_plan_400_when_no_active_subscription(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan(slug="pv-no-sub")
    response = await test_client.post(
        "/billing/change-plan/preview",
        json={"new_plan_id": str(plan.id)},
        headers=auth_headers,
    )
    assert response.status_code == 400


async def _create_invoice(
    db_session,
    workspace_id,
    status: InvoiceStatusEnum = InvoiceStatusEnum.FINALIZED,
    **overrides,
):
    now = utcnow()
    invoice = Invoice(
        number=overrides.pop("number", f"INV-{uuid4().hex[:8]}"),
        period_start=overrides.pop("period_start", now),
        period_end=overrides.pop("period_end", now),
        line_items=overrides.pop("line_items", []),
        subtotal=overrides.pop("subtotal", 9_900),
        credit_applied=overrides.pop("credit_applied", 0),
        total=overrides.pop("total", 9_900),
        currency=overrides.pop("currency", CurrencyEnum.RUB),
        status=status,
        issued_at=overrides.pop("issued_at", now),
        workspace_id=workspace_id,
        **overrides,
    )
    db_session.add(invoice)
    await db_session.commit()
    await db_session.refresh(invoice)
    return invoice


async def test_list_invoices_returns_only_workspace_rows(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_test_user,
):
    await _create_invoice(db_session, test_user.workspace_id, number="INV-OURS")
    other_user = await create_test_user()
    await _create_invoice(db_session, other_user.workspace_id, number="INV-OTHER")

    response = await test_client.get("/billing/invoices", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    numbers = {inv["number"] for inv in body}
    assert "INV-OURS" in numbers
    assert "INV-OTHER" not in numbers


@pytest.mark.parametrize(
    "limit,offset,expected_count",
    [
        (50, 0, 3),
        (2, 0, 2),
        (50, 2, 1),
    ],
    ids=["all", "limit-2", "offset-2"],
)
async def test_list_invoices_pagination(
    test_client,
    auth_headers,
    db_session,
    test_user,
    limit,
    offset,
    expected_count,
):
    for i in range(3):
        await _create_invoice(db_session, test_user.workspace_id, number=f"INV-{i}")
    response = await test_client.get(f"/billing/invoices?limit={limit}&offset={offset}", headers=auth_headers)
    assert response.status_code == 200
    assert len(response.json()) == expected_count


async def test_get_invoice_returns_full_record(test_client, auth_headers, db_session, test_user):
    invoice = await _create_invoice(db_session, test_user.workspace_id, total=12_345)
    response = await test_client.get(f"/billing/invoices/{invoice.id}", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(invoice.id)
    assert body["total"] == 12_345


async def test_get_invoice_404_for_other_workspace(test_client, auth_headers, db_session, create_test_user):
    other_user = await create_test_user()
    invoice = await _create_invoice(db_session, other_user.workspace_id)
    response = await test_client.get(f"/billing/invoices/{invoice.id}", headers=auth_headers)
    assert response.status_code == 404


async def test_get_invoice_404_for_missing_id(test_client, auth_headers):
    response = await test_client.get(f"/billing/invoices/{uuid4()}", headers=auth_headers)
    assert response.status_code == 404
