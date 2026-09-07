from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.enums.billing import TRIAL_PLAN_SLUG, BillingIntervalEnum, PaymentProviderEnum, SubscriptionStatusEnum
from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.payments.base import CardProvider, WebhookEvent
from src.models.billing import BillingPlan, Subscription
from src.models.workspace import WorkspaceInvite
from src.services.billing import CallUsage, can_workspace_make_calls, price_running_total
from src.services.payment import PaymentService
from src.services.payment_errors import ActiveSubscriptionExists
from src.services.trial import get_trial_summary
from src.services.user import UserService
from src.utils.time_utils import utcnow


async def test_signup_creates_trial_subscription(db_session):
    svc = UserService(db_session)
    user = await svc.create_user(email=f"sub-signup-{uuid4()}@example.com", password="testpass12345")

    result = await db_session.execute(
        select(Subscription).where(Subscription.workspace_id == user.memberships[0].workspace_id)
    )
    subs = list(result.scalars().all())
    assert len(subs) == 1, "signup must provision exactly one Subscription row"

    sub = subs[0]
    assert sub.status == SubscriptionStatusEnum.TRIALING
    assert sub.payment_provider is None, "TRIALING rows are card-less per CHECK constraint"
    assert sub.billing_interval == BillingIntervalEnum.MONTHLY

    plan_result = await db_session.execute(select(BillingPlan).where(BillingPlan.id == sub.plan_id))
    plan = plan_result.scalar_one()
    assert plan.slug == TRIAL_PLAN_SLUG
    assert plan.included_minutes > 0
    assert plan.price_per_extra_minute == 0
    assert plan.is_active is False, "trial plan must be hidden from /billing/plans"


async def test_signup_trial_period_end_is_null(db_session):
    before = utcnow()
    svc = UserService(db_session)
    user = await svc.create_user(email=f"period-{uuid4()}@example.com", password="testpass12345")

    result = await db_session.execute(
        select(Subscription).where(Subscription.workspace_id == user.memberships[0].workspace_id)
    )
    sub = result.scalar_one()

    assert sub.current_period_start >= before
    assert sub.current_period_end is None


async def test_invited_user_does_not_get_own_trial_subscription(db_session, create_test_user):
    owner = await create_test_user()
    invite = WorkspaceInvite(
        workspace_id=owner.workspace_id,
        code=f"invite-{uuid4().hex[:8]}",
        role=WorkspaceRoleEnum.MEMBER,
        expires_at=utcnow() + timedelta(days=7),
        max_uses=10,
        created_by_id=owner.user.id,
    )
    db_session.add(invite)
    await db_session.commit()

    svc = UserService(db_session)
    invitee = await svc.create_user(
        email=f"invitee-{uuid4()}@example.com",
        password="testpass12345",
        invite_code=invite.code,
    )

    assert invitee.memberships[0].workspace_id == owner.workspace_id
    result = await db_session.execute(select(Subscription).where(Subscription.workspace_id == owner.workspace_id))
    subs = list(result.scalars().all())
    assert len(subs) == 1
    assert subs[0].status == SubscriptionStatusEnum.TRIALING


@pytest.mark.parametrize(
    "usage_seconds,included_minutes,expected_allowed,reason_substr",
    [
        # Fresh trial, no prior usage.
        (0, 60, True, ""),
        # Just under the cap — still allowed.
        (3599, 60, True, ""),
        # Exactly at the cap — blocked.
        (3600, 60, False, "пробн"),
        # Well over — blocked.
        (4200, 60, False, "пробн"),
        # included_minutes = 0 means trial is disabled at the plan level.
        (0, 0, False, "пробн"),
    ],
)
async def test_trial_admit_vs_usage(
    db_session,
    test_user,
    create_subscription,
    create_billing_plan,
    usage_seconds: int,
    included_minutes: int,
    expected_allowed: bool,
    reason_substr: str,
):
    trial_plan = await create_billing_plan(
        slug=f"trial-admit-{uuid4().hex[:8]}",
        included_minutes=included_minutes,
        price_per_extra_minute=0,
        monthly_price=0,
        yearly_price=0,
        is_active=False,
    )
    await create_subscription(
        plan=trial_plan,
        status=SubscriptionStatusEnum.TRIALING,
        payment_provider=None,
        cycle_bundle_seconds_used=usage_seconds,
    )

    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is expected_allowed
    if reason_substr:
        assert reason_substr in reason.lower()


async def test_trial_does_not_expire_on_wall_clock(db_session, test_user, create_subscription):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.TRIALING,
        payment_provider=None,
        current_period_start=now - timedelta(days=60),
        current_period_end=now - timedelta(days=1),
    )
    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is True, reason


async def test_cancelled_subscription_blocks_admit(db_session, test_user, create_subscription):
    await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    allowed, reason = await can_workspace_make_calls(db_session, test_user.workspace_id)
    assert allowed is False
    assert "отменена" in reason.lower()


async def test_billing_trial_plan_overage_is_zero(create_subscription, create_billing_plan, create_billable_call):
    trial_plan = await create_billing_plan(
        slug=f"trial-overage-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=0,
        monthly_price=0,
        yearly_price=0,
        is_active=False,
    )
    await create_subscription(
        plan=trial_plan,
        status=SubscriptionStatusEnum.TRIALING,
        payment_provider=None,
        cycle_bundle_seconds_used=540,
    )

    call = await create_billable_call(120)
    assert call.billing_included_seconds == 600
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 120))
    assert cost == 0


async def test_checkout_succeeds_while_on_trial(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)

    mock_result = AsyncMock()
    mock_result.success = True
    mock_result.checkout_token = "tok_trial_convert"
    mock_result.redirect_url = "https://pay.example.com/tok"
    mock_result.provider_payment_id = "prov_1"

    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider):
        resp = await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )
    assert resp.checkout_token == "tok_trial_convert"


async def test_checkout_rejects_already_active_subscription(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    service = PaymentService(db_session)

    with pytest.raises(ActiveSubscriptionExists):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="me@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_successful_payment_upgrades_trial_sub_to_active_in_place(
    db_session,
    test_user,
    test_billing_plan,
    create_payment,
):
    service = PaymentService(db_session)

    pre_sub = await service.get_subscription(test_user.workspace_id)
    assert pre_sub is not None
    assert pre_sub.status == SubscriptionStatusEnum.TRIALING
    original_sub_id = pre_sub.id

    payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        provider_transaction_id="txn-trial-convert",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-trial-convert",
        amount=test_billing_plan.monthly_price,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
        token="tok_first_paid_charge",
    )

    await service.process_payment_webhook(event, PaymentProviderEnum.CLOUDPAYMENTS)

    result = await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    subs = list(result.scalars().all())
    assert len(subs) == 1
    upgraded = subs[0]
    assert upgraded.id == original_sub_id, "checkout must UPSERT the trial row, not replace it"
    assert upgraded.status == SubscriptionStatusEnum.ACTIVE
    assert upgraded.plan_id == test_billing_plan.id
    assert upgraded.payment_provider == PaymentProviderEnum.CLOUDPAYMENTS


async def test_get_trial_summary_returns_none_for_non_trial(test_user, create_subscription):
    subscription = await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    summary = get_trial_summary(subscription)
    assert summary is None


def test_get_trial_summary_returns_none_without_subscription():
    assert get_trial_summary(None) is None


async def test_get_trial_summary_returns_usage_payload(db_session, test_user):
    subscription = await PaymentService(db_session).get_subscription(test_user.workspace_id)
    summary = get_trial_summary(subscription)
    assert summary is not None
    assert summary["plan_name"] == "Trial"
    assert summary["included_minutes"] == 60
    assert summary["used_minutes"] == 0
    assert summary["remaining_minutes"] == 60
    assert summary["at_cap"] is False


async def test_get_trial_summary_rounds_used_minutes_up(test_user, db_session):
    # 1 second of usage → should read as "1 minute used" / "59 remaining".
    await db_session.execute(
        update(Subscription)
        .where(Subscription.workspace_id == test_user.workspace_id)
        .values(cycle_bundle_seconds_used=1)
    )
    await db_session.commit()
    subscription = await PaymentService(db_session).get_subscription(test_user.workspace_id)
    summary = get_trial_summary(subscription)
    assert summary is not None
    assert summary["used_minutes"] == 1
    assert summary["remaining_minutes"] == 59
    assert summary["at_cap"] is False


async def test_get_trial_summary_flags_at_cap(db_session, test_user, create_subscription, create_billing_plan):
    trial_plan = await create_billing_plan(
        slug=f"trial-cap-{uuid4().hex[:8]}",
        included_minutes=10,
        price_per_extra_minute=0,
        monthly_price=0,
        yearly_price=0,
        is_active=False,
    )
    await create_subscription(
        plan=trial_plan,
        status=SubscriptionStatusEnum.TRIALING,
        payment_provider=None,
        cycle_bundle_seconds_used=600,  # 10 min exactly
    )

    subscription = await PaymentService(db_session).get_subscription(test_user.workspace_id)
    summary = get_trial_summary(subscription)
    assert summary is not None
    assert summary["at_cap"] is True
    assert summary["remaining_minutes"] == 0
