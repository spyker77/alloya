from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select, update

from src.enums.billing import (
    BillingIntervalEnum,
    CostCategoryEnum,
    PaymentChannelEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.telephony import CallStatusEnum
from src.infrastructure.payments.base import WebhookEvent, poll_wire_payment
from src.models.billing import Subscription
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.services.billing import SETTLEMENT_FAILED_KEY, CallUsage, settle_call_usage
from src.services.payment_reconciler import CARD_MAX_AGE, LOOKBACK, STALE_AFTER, PaymentReconciler
from src.utils.time_utils import utcnow


def _make_provider(event: WebhookEvent | None = None, raise_exc: Exception | None = None) -> MagicMock:
    provider = MagicMock()
    if raise_exc is not None:
        provider.get_status = AsyncMock(side_effect=raise_exc)
    else:
        provider.get_status = AsyncMock(return_value=event)
    return provider


async def _make_stale_payment(create_payment, **overrides):
    stale_created = utcnow() - (STALE_AFTER + timedelta(minutes=1))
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
        "still_pending": 0,
        "expired_to_failed": 0,
        "unresolved_unknown": 0,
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
    assert stats["succeeded"] == stats["failed"] == stats["errors"] == 0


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


async def test_reconcile_classifies_failed_event(create_payment, db_session):
    payment = await _make_stale_payment(create_payment, provider_transaction_id="txn-failed")
    await db_session.commit()

    event = WebhookEvent(
        event_type="payment.failed",
        provider_transaction_id="txn-failed",
        amount=payment.amount,
        currency="RUB",
        metadata={"payment_id": str(payment.id)},
    )

    with patch("src.services.payment_reconciler.create_payment_provider") as mock_factory:
        mock_factory.return_value = _make_provider(event=event)
        stats = await PaymentReconciler().reconcile()

    assert stats["checked"] == 1
    assert stats["failed"] == 1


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


async def test_reconcile_fails_out_aged_orphan_card_payment(db_session, create_payment):
    payment = await create_payment(
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        created_at=utcnow() - (CARD_MAX_AGE + timedelta(hours=1)),
    )
    await db_session.commit()

    with patch(
        "src.services.payment_reconciler.create_payment_provider",
        return_value=_make_provider(event=None),
    ):
        stats = await PaymentReconciler().reconcile()

    assert stats["expired_to_failed"] >= 1
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.FAILED
    assert payment.provider_data.get("reconcile_reason") == "reconcile_exhausted"


async def test_reconcile_keeps_recent_orphan_card_payment_pending(db_session, create_payment):
    # Stale enough to be checked, but younger than CARD_MAX_AGE — give it another pass.
    payment = await create_payment(
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        created_at=utcnow() - (STALE_AFTER + timedelta(minutes=1)),
    )
    await db_session.commit()

    with patch(
        "src.services.payment_reconciler.create_payment_provider",
        return_value=_make_provider(event=None),
    ):
        stats = await PaymentReconciler().reconcile()

    assert stats["still_pending"] >= 1
    assert stats["expired_to_failed"] == 0
    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.PENDING


async def test_a_failed_settlement_is_recovered_on_the_next_sweep(
    db_session,
    create_subscription,
    create_call,
    test_user,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.execute(
        update(Call)
        .where(Call.id == call.id)
        .values(
            billed_cost=None,
            cost_details={SETTLEMENT_FAILED_KEY: True},
        )
    )
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 1
    row = (await db_session.execute(select(Call).where(Call.id == call.id))).scalar_one()
    await db_session.refresh(row)
    assert row.billed_cost is not None
    assert SETTLEMENT_FAILED_KEY not in (row.cost_details or {})


async def test_recovery_ignores_calls_that_settled_normally(db_session, create_subscription, create_call, test_user):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    healthy = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    failed = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.execute(
        update(Call)
        .where(Call.id == failed.id)
        .values(
            billed_cost=None,
            cost_details={SETTLEMENT_FAILED_KEY: True},
        )
    )
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 1
    untouched = (await db_session.execute(select(Call).where(Call.id == healthy.id))).scalar_one()
    await db_session.refresh(untouched)
    charges = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.call_id == healthy.id,
                    CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                )
            )
        )
        .scalars()
        .all()
    )
    assert charges == []


async def test_recovery_leaves_the_flag_when_settling_fails_again(
    db_session,
    create_subscription,
    create_call,
    test_user,
    monkeypatch,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    await db_session.execute(
        update(Call)
        .where(Call.id == call.id)
        .values(
            billed_cost=None,
            cost_details={SETTLEMENT_FAILED_KEY: True},
        )
    )
    await db_session.commit()

    async def _explode(usage):
        raise RuntimeError("debit still unavailable")

    monkeypatch.setattr("src.services.payment_reconciler.settle_call_usage", _explode)

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 0
    assert stats["settlement_errors"] == 1
    row = (await db_session.execute(select(Call).where(Call.id == call.id))).scalar_one()
    await db_session.refresh(row)
    assert row.cost_details[SETTLEMENT_FAILED_KEY] is True  # still marked, so the next sweep retries


async def test_recovery_does_not_reach_back_beyond_the_lookback_window(
    db_session,
    create_subscription,
    create_call,
    test_user,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow() - LOOKBACK - timedelta(hours=1))
    await db_session.execute(
        update(Call)
        .where(Call.id == call.id)
        .values(
            billed_cost=None,
            cost_details={SETTLEMENT_FAILED_KEY: True},
        )
    )
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 0


async def test_recovery_never_double_charges_an_already_settled_call(
    db_session,
    create_subscription,
    create_call,
    test_user,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = await create_call(status=CallStatusEnum.COMPLETED, ended_at=utcnow())
    first = await settle_call_usage(
        CallUsage(
            workspace_id=test_user.workspace_id,
            call_id=call.id,
            seconds=call.duration,
        )
    )
    await db_session.execute(update(Call).where(Call.id == call.id).values(cost_details={SETTLEMENT_FAILED_KEY: True}))
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 1
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    await db_session.refresh(sub)
    assert sub.credit_balance == 100_000 - first


async def test_the_card_sweep_never_selects_a_wire_row(create_payment, db_session):
    await _make_stale_payment(create_payment, payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS)
    await db_session.commit()

    with patch("src.services.payment_reconciler.create_payment_provider") as mock_factory:
        stats = await PaymentReconciler().reconcile()

    mock_factory.assert_not_called()
    assert stats["checked"] == 0
    assert stats["errors"] == 0


async def test_the_wire_poller_picks_the_resource_and_key_from_the_payment():
    calls: list[tuple[str, str]] = []

    class _Recorder:
        def polls_channel(self, channel):
            return True

        async def get_invoice_status(self, document_id):
            calls.append(("invoice", document_id))
            return None

        async def get_sbp_status(self, qrc_id):
            calls.append(("sbp", qrc_id))
            return None

    await poll_wire_payment(_Recorder(), "1762800000123", {"document_id": "doc-uuid"})
    await poll_wire_payment(_Recorder(), "qrc-9", {"channel": PaymentChannelEnum.SBP_B2B, "qr_id": "qrc-9"})

    assert calls == [("invoice", "doc-uuid"), ("sbp", "qrc-9")]


async def test_a_call_that_ended_in_error_is_still_billed_for_the_seconds_it_used(
    db_session,
    create_subscription,
    create_call,
    test_user,
):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = await create_call(status=CallStatusEnum.ERROR, ended_at=utcnow())
    await db_session.execute(
        update(Call)
        .where(Call.id == call.id)
        .values(
            billed_cost=None,
            cost_details={SETTLEMENT_FAILED_KEY: True},
        )
    )
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 1
    row = (await db_session.execute(select(Call).where(Call.id == call.id))).scalar_one()
    await db_session.refresh(row)
    assert row.billed_cost is not None
    assert SETTLEMENT_FAILED_KEY not in (row.cost_details or {})


async def test_a_cancelled_call_is_not_dragged_into_billing(db_session, create_subscription, create_call, test_user):
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE, credit_balance=100_000)
    call = await create_call(status=CallStatusEnum.CANCELLED, ended_at=utcnow())
    await db_session.execute(
        update(Call)
        .where(Call.id == call.id)
        .values(
            billed_cost=None,
            cost_details={SETTLEMENT_FAILED_KEY: True},
        )
    )
    await db_session.commit()

    stats = await PaymentReconciler().reconcile_failed_settlements()

    assert stats["settlements_recovered"] == 0
