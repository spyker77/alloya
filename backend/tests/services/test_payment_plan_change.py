from datetime import timedelta
from uuid import uuid4

import pytest

from src.enums.billing import SubscriptionStatusEnum
from src.services.payment import PaymentService
from src.services.payment_errors import PaidPeriodEnded, SubscriptionNotCancelling
from src.utils.time_utils import utcnow


async def test_subscription_cancel_at_period_end(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    cancelled = await service.cancel_subscription(sub.workspace_id)
    assert cancelled is not None
    assert cancelled.cancel_at_period_end is True
    assert cancelled.cancelled_at is not None
    # Status stays ACTIVE until the renewal cron flips it at current_period_end.
    assert cancelled.status == SubscriptionStatusEnum.ACTIVE


async def test_subscription_cancel_no_subscription(db_session):
    service = PaymentService(db_session)
    result = await service.cancel_subscription(uuid4())
    assert result is None


async def test_subscription_resume_undoes_a_pending_cancellation(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    await service.cancel_subscription(sub.workspace_id)

    resumed = await service.resume_subscription(sub.workspace_id)

    assert resumed is not None
    assert resumed.cancel_at_period_end is False
    assert resumed.cancelled_at is None
    assert resumed.status == SubscriptionStatusEnum.ACTIVE


async def test_subscription_resume_rejects_a_subscription_that_is_not_cancelling(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()

    with pytest.raises(SubscriptionNotCancelling):
        await service.resume_subscription(sub.workspace_id)


@pytest.mark.breaks_money_specification(
    "lapses the period past the grace so a renewal is due; the sweep that would have renewed or dunned it is the code under test, not a precondition"
)
async def test_subscription_resume_rejects_once_the_paid_period_has_lapsed(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription(cancel_at_period_end=True, current_period_end=utcnow() - timedelta(days=2))

    with pytest.raises(PaidPeriodEnded):
        await service.resume_subscription(sub.workspace_id)


async def test_subscription_resume_no_subscription(db_session):
    service = PaymentService(db_session)
    assert await service.resume_subscription(uuid4()) is None


@pytest.mark.parametrize(
    "initial_status",
    [SubscriptionStatusEnum.CANCELLED, SubscriptionStatusEnum.PAST_DUE],
    ids=["already_cancelled", "past_due"],
)
async def test_cancel_respects_existing_terminal_state_and_paid_coverage(
    db_session,
    create_subscription,
    initial_status,
):
    service = PaymentService(db_session)
    cancelled_at = utcnow() - timedelta(days=1) if initial_status == SubscriptionStatusEnum.CANCELLED else None
    sub = await create_subscription(status=initial_status, cancelled_at=cancelled_at)
    result = await service.cancel_subscription(sub.workspace_id)
    assert result is not None
    assert result.status == initial_status
    if initial_status == SubscriptionStatusEnum.CANCELLED:
        assert result.cancel_at_period_end is False
        assert result.cancelled_at == cancelled_at
    else:
        assert result.cancel_at_period_end is True
        assert result.cancelled_at is not None
