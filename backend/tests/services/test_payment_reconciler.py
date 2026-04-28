from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.enums.billing import BillingIntervalEnum, PaymentProviderEnum, PaymentStatusEnum
from src.infrastructure.payments import WebhookEvent
from src.services.payment_reconciler import PaymentReconciler
from src.utils.time_utils import utcnow


def _make_provider(event: WebhookEvent | None = None, raise_exc: Exception | None = None) -> MagicMock:
    """Build a mock provider with ``get_payment_status`` returning ``event``."""
    provider = MagicMock()
    if raise_exc is not None:
        provider.get_payment_status = AsyncMock(side_effect=raise_exc)
    else:
        provider.get_payment_status = AsyncMock(return_value=event)
    return provider


async def _make_stale_payment(create_payment, **overrides):
    """A PENDING payment backdated past the stale cutoff so the reconciler picks it up."""
    stale_created = utcnow() - (PaymentReconciler._STALE_AFTER + timedelta(minutes=1))
    data = {
        "status": PaymentStatusEnum.PENDING,
        "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
        "created_at": stale_created,
    }
    data.update(overrides)
    return await create_payment(**data)


async def test_reconcile_empty_returns_zero_stats(db_session):
    await db_session.commit()
    reconciler = PaymentReconciler()
    stats = await reconciler.reconcile()

    assert stats == {
        "checked": 0,
        "succeeded": 0,
        "failed": 0,
        "refunded": 0,
        "still_pending": 0,
        "errors": 0,
    }


async def test_reconcile_skips_recent_pending(create_payment, db_session):
    # Default `created_at` from `create_payment` is ``now`` — well under the cutoff.
    await create_payment(status=PaymentStatusEnum.PENDING)
    await db_session.commit()

    with patch("src.services.payment_reconciler.create_payment_provider") as mock_factory:
        stats = await PaymentReconciler().reconcile()

    assert stats["checked"] == 0
    # Provider factory was never invoked because nothing was old enough to reconcile.
    mock_factory.assert_not_called()


async def test_reconcile_still_pending_counts_and_does_not_replay(create_payment, db_session):
    await _make_stale_payment(create_payment)
    await db_session.commit()

    with patch("src.services.payment_reconciler.create_payment_provider") as mock_factory:
        mock_factory.return_value = _make_provider(event=None)
        stats = await PaymentReconciler().reconcile()

    assert stats["checked"] == 1
    assert stats["still_pending"] == 1
    assert stats["succeeded"] == stats["failed"] == stats["refunded"] == stats["errors"] == 0


async def test_reconcile_replays_succeeded_event(create_payment, test_billing_plan, db_session):
    payment = await _make_stale_payment(
        create_payment,
        amount=test_billing_plan.monthly_price,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="txn-reconcile-ok",
    )
    await db_session.commit()

    event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-reconcile-ok",
        amount=test_billing_plan.monthly_price,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )

    with patch("src.services.payment_reconciler.create_payment_provider") as mock_factory:
        mock_factory.return_value = _make_provider(event=event)
        stats = await PaymentReconciler().reconcile()

    assert stats["checked"] == 1
    assert stats["succeeded"] == 1
    assert stats["still_pending"] == 0

    # The replay must have mutated the payment row via the real webhook handler.
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED


@pytest.mark.parametrize(
    "event_type,counter",
    [
        ("payment.failed", "failed"),
        ("refund.succeeded", "refunded"),
    ],
)
async def test_reconcile_classifies_terminal_events(event_type, counter, create_payment, db_session):
    payment = await _make_stale_payment(create_payment, provider_transaction_id=f"txn-{counter}")
    await db_session.commit()

    event = WebhookEvent(
        event_type=event_type,
        provider_transaction_id=f"txn-{counter}",
        amount=payment.amount,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )

    with patch("src.services.payment_reconciler.create_payment_provider") as mock_factory:
        mock_factory.return_value = _make_provider(event=event)
        stats = await PaymentReconciler().reconcile()

    assert stats["checked"] == 1
    assert stats[counter] == 1


async def test_reconcile_swallows_provider_exception(create_payment, db_session):
    good_payment = await _make_stale_payment(create_payment, provider_transaction_id="txn-good")
    await _make_stale_payment(create_payment, provider_transaction_id="txn-bad")
    await db_session.commit()

    good_event = WebhookEvent(
        event_type="payment.succeeded",
        provider_transaction_id="txn-good",
        amount=good_payment.amount,
        currency="RUB",
        metadata={"payment_id": str(good_payment.id)},
    )

    call_count = 0

    def factory(_provider_enum):
        nonlocal call_count
        call_count += 1
        # First payment: provider raises. Second: returns a clean succeeded event.
        if call_count == 1:
            return _make_provider(raise_exc=RuntimeError("upstream down"))
        return _make_provider(event=good_event)

    with patch("src.services.payment_reconciler.create_payment_provider", side_effect=factory):
        stats = await PaymentReconciler().reconcile()

    assert stats["checked"] == 2
    assert stats["errors"] == 1
    # Good one still went through.
    assert stats["succeeded"] == 1
