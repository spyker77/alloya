import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import time_machine
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import joinedload

from src.ai.models import Unit, price_usage
from src.enums.billing import BalanceReasonEnum, CostCategoryEnum, EntitlementHoldReasonEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.exolve_rental_manager import MINOR_UNITS_PER_MAJOR, _major_to_minor
from src.models.balance_entry import BalanceEntry
from src.models.billing import RENEWAL_GRACE, BillingPlan, Subscription
from src.models.call import Call
from src.models.cost_event import CostEvent
from src.models.usage_cycle import SubscriptionUsageCycle
from src.services.billing import (
    CallUsage,
    _calculate_plan_cost,
    capture_call_billing,
    price_running_total,
    resolve_entitlement,
    settle_call_usage,
)
from src.services.call_billing import checkpoint_usage_cycle, rebase_bundle_usage
from src.services.cost_tracking import CostService
from src.services.dial_errors import BillingNotAllowed
from src.services.financial_lock import lock_workspace_subscription
from src.services.ledger import apply_balance_delta
from src.services.subscription_state import transition
from src.utils.time_utils import utcnow
from tests.billing._spec import report, usage_cycle_write_sites
from tests.conftest import TEST_USD_TO_RUB

USAGE_CYCLE_CHOKEPOINT = "src/services/usage_cycle.py"


async def _count_cost_events(workspace_id) -> int:
    async with db_context() as db:
        result = await db.execute(
            select(func.count()).select_from(CostEvent).where(CostEvent.workspace_id == workspace_id)
        )
        return result.scalar_one()


async def _get_single_cost_event(workspace_id) -> CostEvent:
    async with db_context() as db:
        result = await db.execute(select(CostEvent).where(CostEvent.workspace_id == workspace_id))
        return result.scalar_one()


async def test_record_cost_realtime(test_user):
    units = {
        Unit.INPUT_TEXT_TOKEN: 100,
        Unit.OUTPUT_TEXT_TOKEN: 50,
        Unit.INPUT_AUDIO_SECOND: 20,
        Unit.OUTPUT_AUDIO_SECOND: 10,
    }
    expected_rub = price_usage("speech-realtime-max-tts-live", units)

    await CostService.record_cost(
        test_user.workspace_id,
        None,
        CostCategoryEnum.REALTIME_TOKENS,
        "speech-realtime-max-tts-live",
        units,
    )

    event = await _get_single_cost_event(test_user.workspace_id)
    assert event.category == CostCategoryEnum.REALTIME_TOKENS
    assert event.amount_minor == round(expected_rub * 100)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "speech-realtime-max-tts-live"
    assert event.workspace_id == test_user.workspace_id
    assert event.detail["usage"]["input_text_token"] == 100
    assert event.detail["usage"]["input_audio_second"] == 20
    assert event.detail["usage"]["output_audio_second"] == 10
    assert event.detail["provider_currency"] == CurrencyEnum.RUB.value
    assert event.detail["provider_amount"] == pytest.approx(expected_rub)
    assert event.detail["provider_cost_usd"] == pytest.approx(round(expected_rub / TEST_USD_TO_RUB, 6))
    assert event.detail["usd_to_rub"] == TEST_USD_TO_RUB


async def test_record_cost_zero_units_skipped(test_user):
    await CostService.record_cost(test_user.workspace_id, None, CostCategoryEnum.PLAYGROUND, "gpt-6-sol", {})
    assert await _count_cost_events(test_user.workspace_id) == 0


async def test_record_chat_completion(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.POST_CALL_ANALYSIS,
        "gpt-6-sol",
        500,
        100,
    )

    event = await _get_single_cost_event(test_user.workspace_id)
    assert event.category == CostCategoryEnum.POST_CALL_ANALYSIS
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "gpt-6-sol"
    assert event.detail["usage"]["input_text_token"] == 500
    assert event.detail["usage"]["output_text_token"] == 100
    assert event.detail["usd_to_rub"] == TEST_USD_TO_RUB
    assert event.amount_minor == round((500 * 2.0 + 100 * 10.0) / 1e6 * TEST_USD_TO_RUB * 100)


async def test_record_chat_completion_zero_tokens_skipped(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.POST_CALL_ANALYSIS,
        "gpt-6-sol",
        0,
    )

    assert await _count_cost_events(test_user.workspace_id) == 0


async def test_record_chat_completion_extra_detail(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.POST_CALL_ANALYSIS,
        "gpt-6-sol",
        200,
        50,
        extra_detail={"original_query": "test"},
    )

    event = await _get_single_cost_event(test_user.workspace_id)
    assert event.detail["original_query"] == "test"
    assert event.detail["usage"]["input_text_token"] == 200
    assert event.detail["usage"]["output_text_token"] == 50
    assert event.amount_minor == round((200 * 2.0 + 50 * 10.0) / 1e6 * TEST_USD_TO_RUB * 100)


async def test_record_external_usd_telephony(test_user):
    await CostService.record_external_usd(
        test_user.workspace_id,
        CostCategoryEnum.TELEPHONY_VOICE,
        "exolve",
        0.042,
        detail={"call_sid": "CA123"},
    )

    event = await _get_single_cost_event(test_user.workspace_id)
    assert event.category == CostCategoryEnum.TELEPHONY_VOICE
    assert event.amount_minor == round(0.042 * TEST_USD_TO_RUB * 100)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "exolve"
    assert event.detail["call_sid"] == "CA123"
    assert event.detail["provider_cost_usd"] == 0.042
    assert event.detail["usd_to_rub"] == TEST_USD_TO_RUB


async def test_record_external_usd_zero_amount_skipped(test_user):
    await CostService.record_external_usd(test_user.workspace_id, CostCategoryEnum.TELEPHONY_SMS, "exolve", 0.0)
    assert await _count_cost_events(test_user.workspace_id) == 0


async def test_record_cost_none_call_id(test_user):
    await CostService.record_cost(
        test_user.workspace_id,
        None,
        CostCategoryEnum.PLAYGROUND,
        "gpt-6-sol",
        {Unit.OUTPUT_TEXT_TOKEN: 100},
    )

    event = await _get_single_cost_event(test_user.workspace_id)
    assert event.call_id is None


async def test_record_cost_with_call_id(create_call):
    call = await create_call()

    await CostService.record_cost(
        call.workspace_id,
        call.id,
        CostCategoryEnum.PLAYGROUND,
        "gpt-6-sol",
        {Unit.OUTPUT_TEXT_TOKEN: 200},
    )

    event = await _get_single_cost_event(call.workspace_id)
    assert event.call_id == call.id
    assert event.workspace_id == call.workspace_id


async def test_record_cost_error_logged_not_raised(monkeypatch, test_user, caplog):
    monkeypatch.setattr(
        "src.services.cost_tracking.db_context",
        MagicMock(side_effect=RuntimeError("db connection failed")),
    )
    with caplog.at_level("WARNING"):
        await CostService.record_cost(
            test_user.workspace_id,
            None,
            CostCategoryEnum.PLAYGROUND,
            "gpt-6-sol",
            {Unit.OUTPUT_TEXT_TOKEN: 100},
        )
    assert any("db connection failed" in r.message for r in caplog.records)


async def test_record_chat_completion_error_logged_not_raised(monkeypatch, test_user, caplog):
    monkeypatch.setattr(
        "src.services.cost_tracking.db_context",
        MagicMock(side_effect=RuntimeError("db connection failed")),
    )
    with caplog.at_level("WARNING"):
        await CostService.record_chat_completion(
            test_user.workspace_id,
            None,
            CostCategoryEnum.PLAYGROUND,
            "gpt-6-sol",
            100,
            50,
        )
    assert any("Failed to record" in r.message for r in caplog.records)


async def test_record_external_usd_error_logged_not_raised(monkeypatch, test_user, caplog):
    monkeypatch.setattr(
        "src.services.cost_tracking.db_context",
        MagicMock(side_effect=RuntimeError("db connection failed")),
    )
    with caplog.at_level("WARNING"):
        await CostService.record_external_usd(
            test_user.workspace_id,
            CostCategoryEnum.TELEPHONY_VOICE,
            "exolve",
            0.05,
        )
    assert any("Failed to record" in r.message for r in caplog.records)


async def test_call_billing_trial_no_usage_is_free(create_billable_call):
    call = await create_billable_call(60)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 60))
    assert cost == 0


async def test_call_billing_trial_usage_within_bundle_is_free(create_subscription, create_billable_call):
    await create_subscription(status=SubscriptionStatusEnum.TRIALING, cycle_bundle_seconds_used=2700)
    call = await create_billable_call(600)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 600))
    assert cost == 0


async def test_call_billing_paid_plan_partial_overage(create_subscription, create_billable_call):
    await create_subscription(cycle_bundle_seconds_used=59_000)
    call = await create_billable_call(1_500)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 1_500))
    assert cost == 10_000


async def test_call_billing_past_the_bundle_charges_only_the_call(create_subscription, create_billable_call):
    await create_subscription(cycle_bundle_seconds_used=60_100, credit_balance=100_000)

    call = await create_billable_call(600)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 600))

    assert cost == 600 * 1200 // 60


async def test_call_billing_zero_duration():
    cost = await price_running_total(CallUsage(uuid4(), uuid4(), 0))
    assert cost == 0


async def test_call_billing_negative_duration():
    cost = await price_running_total(CallUsage(uuid4(), uuid4(), -10))
    assert cost == 0


async def test_call_billing_no_subscription_charges_zero(test_user, db_session, create_call):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    call = await create_call()
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 60))
    assert cost == 0


async def test_settlement_raises_instead_of_silently_charging_zero(monkeypatch, test_user):
    monkeypatch.setattr(
        "src.services.billing.db_context",
        MagicMock(side_effect=RuntimeError("db connection failed")),
    )
    with pytest.raises(RuntimeError):
        await settle_call_usage(CallUsage(workspace_id=test_user.workspace_id, call_id=uuid4(), seconds=60))


@pytest.mark.parametrize(
    "billable_seconds,price_per_extra_minute_minor,expected",
    [
        (0, 1200, 0),
        (-10, 1200, 0),
        (60, 1200, 1200),
        (30, 1200, 600),
        (120, 1000, 2000),
        (90, 800, 1200),
        (1, 1200, 20),
    ],
)
def test_calculate_plan_cost(billable_seconds, price_per_extra_minute_minor, expected):
    result = _calculate_plan_cost(billable_seconds, price_per_extra_minute_minor)
    assert result == expected


async def test_plan_billing_all_included(create_subscription, create_billable_call):
    await create_subscription()
    call = await create_billable_call(300)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 300))
    assert cost == 0


async def test_plan_billing_all_included_max(create_subscription, create_billable_call):
    await create_subscription()
    call = await create_billable_call(60_000)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 60_000))
    assert cost == 0


async def test_plan_billing_full_overage(create_subscription, create_billable_call):
    await create_subscription(cycle_bundle_seconds_used=60_000, credit_balance=100_000)

    call = await create_billable_call(120)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 120))
    assert cost == 2400


async def test_plan_billing_period_scoping(create_subscription, create_call, create_billable_call):
    now = utcnow()
    await create_subscription(
        current_period_start=now - timedelta(hours=12),
        current_period_end=now + timedelta(hours=12),
    )
    await create_call(duration=59_000, created_at=now - timedelta(days=2))

    call = await create_billable_call(300)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 300))
    assert cost == 0


async def test_plan_billing_different_rate(create_billing_plan, create_subscription, create_billable_call):
    now = utcnow()
    oasis_plan = await create_billing_plan(
        name="Oasis",
        slug="oasis-billing-test",
        tier="oasis",
        monthly_price=9_900_000,
        currency=CurrencyEnum.RUB,
        included_minutes=100,
        price_per_extra_minute=800,
        is_active=True,
        sort_order=2,
    )

    await create_subscription(
        plan=oasis_plan,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
        cycle_bundle_seconds_used=6_000,
        credit_balance=100_000,
    )

    call = await create_billable_call(60)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 60))
    assert cost == 800


async def test_plan_billing_past_due_keeps_its_bundle_during_promised_service(
    create_subscription,
    create_billable_call,
):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
        credit_balance=100_000,
    )

    call = await create_billable_call(300)
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 300))

    assert cost == 0


async def test_running_total_keeps_captured_bundle_after_cancellation(
    db_session,
    create_subscription,
    create_billable_call,
):
    subscription = await create_subscription()
    call = await create_billable_call(60)
    transition(subscription, SubscriptionStatusEnum.CANCELLED, "cancelled after capture")
    await db_session.commit()

    assert await price_running_total(CallUsage(call.workspace_id, call.id, 60)) == 0


@pytest.mark.parametrize(
    "major,expected_minor",
    [
        (0, 0),
        (1, 100),
        (9.90, 990),
        (370.00, 37_000),
        (None, 0),
        ("123.45", 12_345),
    ],
)
def test_major_to_minor_uses_consistent_100x_ratio(major, expected_minor):
    assert _major_to_minor(major) == expected_minor


def test_minor_units_per_major_is_documented_value():
    assert MINOR_UNITS_PER_MAJOR == 100


@pytest.mark.parametrize(
    "billable_seconds,price_per_minute_minor,expected_minor",
    [
        (0, 990, 0),
        (0, 350, 0),
        (-30, 990, 0),
        (60, 990, 990),
        (60, 350, 350),
        (60, 11, 11),
        (90, 990, 1485),
        (3600, 990, 59_400),
        (1, 990, 16),
    ],
)
def test_calculate_plan_cost_is_currency_agnostic(
    billable_seconds: int, price_per_minute_minor: int, expected_minor: int
):
    assert _calculate_plan_cost(billable_seconds, price_per_minute_minor) == expected_minor


async def test_settling_a_call_allocates_only_what_the_bundle_had_left(committed_billing_world):
    sub = await committed_billing_world.subscription()
    async with db_context() as db:
        await db.execute(update(Subscription).where(Subscription.id == sub.id).values(cycle_bundle_seconds_used=59_700))
        await db.commit()
    call_id = await committed_billing_world.add_completed_call(duration=600)

    billed = await settle_call_usage(
        CallUsage(workspace_id=committed_billing_world.workspace_id, call_id=call_id, seconds=600)
    )

    assert billed == 6_000
    assert (await committed_billing_world.subscription()).cycle_bundle_seconds_used == 60_000


async def _admitting_subscription(create_subscription, db_session, state: str, **overrides):
    now = utcnow()
    if state == "trialing":
        base = {"status": SubscriptionStatusEnum.TRIALING, "current_period_start": now - timedelta(hours=1)}
    elif state == "active_paid":
        base = {
            "status": SubscriptionStatusEnum.ACTIVE,
            "current_period_start": now - timedelta(days=1),
            "current_period_end": now + timedelta(days=29),
            "credit_balance": 100_000,
        }
    elif state == "past_due_balance":
        base = {
            "status": SubscriptionStatusEnum.PAST_DUE,
            "current_period_start": now - timedelta(days=31),
            "current_period_end": now - timedelta(days=1),
            "credit_balance": 100_000,
        }
    else:
        raise AssertionError(state)
    sub = await create_subscription(**base, **overrides)
    loaded = await db_session.execute(
        select(Subscription).options(joinedload(Subscription.plan)).where(Subscription.id == sub.id)
    )
    return loaded.unique().scalar_one()


@pytest.mark.parametrize("state", ["trialing", "active_paid", "past_due_balance"])
async def test_spend_cap_blocks_in_every_admitting_state(create_subscription, db_session, state):
    sub = await _admitting_subscription(
        create_subscription,
        db_session,
        state,
        spend_cap=50_000,
        cycle_debit_minor=50_000,
    )

    entitlement = await resolve_entitlement(sub)

    assert entitlement.admits is False
    assert entitlement.blocked_i18n_key == "billing_blocked_spend_cap"


@pytest.mark.parametrize("state", ["trialing", "active_paid", "past_due_balance"])
async def test_spend_cap_admits_when_under_the_cap(create_subscription, db_session, state):
    sub = await _admitting_subscription(
        create_subscription,
        db_session,
        state,
        spend_cap=50_000,
        cycle_debit_minor=49_999,
    )

    assert (await resolve_entitlement(sub)).admits is True


@pytest.mark.parametrize("state", ["trialing", "active_paid", "past_due_balance"])
async def test_no_cap_admits_regardless_of_spend(create_subscription, db_session, state):
    sub = await _admitting_subscription(
        create_subscription,
        db_session,
        state,
        spend_cap=None,
        cycle_debit_minor=10_000_000,
    )

    assert (await resolve_entitlement(sub)).admits is True


@pytest.mark.parametrize(
    "hold_reason",
    [None, EntitlementHoldReasonEnum.CARD_RETRY, EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN],
)
@pytest.mark.parametrize("capture_offset_us", [-1, 0])
async def test_capture_uses_one_post_lock_instant_across_grace_and_hold_expiry(hold_reason, capture_offset_us):
    paid_end = datetime(2026, 10, 9, tzinfo=UTC)
    expires = paid_end + RENEWAL_GRACE + (timedelta(days=2) if hold_reason is not None else timedelta())
    plan = BillingPlan(id=uuid4(), included_minutes=1_000, currency=CurrencyEnum.RUB)
    sub = Subscription(
        plan=plan,
        plan_id=plan.id,
        previous_plan_id=None,
        status=SubscriptionStatusEnum.ACTIVE,
        current_period_start=datetime(2026, 9, 9, tzinfo=UTC),
        current_period_end=paid_end,
        billing_anchor_day=9,
        usage_anchor_day=1,
        usage_cycle_start=datetime(2026, 10, 1, tzinfo=UTC),
        cycle_bundle_seconds_used=120,
        cycle_debit_minor=250,
        credit_balance=100_000,
        entitlement_hold_until=expires if hold_reason is not None else None,
        entitlement_hold_reason=hold_reason,
        access_suspended_at=None,
    )
    captured_at = expires + timedelta(microseconds=capture_offset_us)
    call = Call(id=uuid4(), workspace_id=uuid4(), currency=plan.currency)
    cycle = SubscriptionUsageCycle(starts_at=sub.usage_cycle_start, bundle_seconds_used=120)
    persisted = (None, None, None, plan.currency, None)
    locked = False

    async def lock(db, workspace_id):
        nonlocal locked
        locked = True
        return sub

    def clock():
        assert locked
        return captured_at

    async def execute(statement, **kwargs):
        nonlocal persisted
        if statement.is_update:
            params = statement.compile().params
            persisted = tuple(
                params[name]
                for name in (
                    "billing_plan_id",
                    "billing_cycle_start",
                    "billing_included_seconds",
                    "currency",
                    "started_at",
                )
            )
        return MagicMock(one=lambda: persisted, one_or_none=lambda: persisted)

    db = AsyncMock()
    db.execute.side_effect = execute
    blocked = capture_offset_us == 0 and hold_reason is EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN
    with (
        patch("src.services.billing.lock_workspace_subscription", side_effect=lock),
        patch("src.services.billing.utcnow", side_effect=clock) as read_clock,
        patch("src.services.billing.checkpoint_usage_cycle", AsyncMock(return_value=cycle)) as checkpoint,
        time_machine.travel(expires + timedelta(seconds=1), tick=False),
    ):
        if blocked:
            with pytest.raises(BillingNotAllowed):
                await capture_call_billing(db, call)
            checkpoint.assert_not_awaited()
            assert persisted == (None, None, None, plan.currency, None)
        else:
            assert await capture_call_billing(db, call) == captured_at
            assert call.started_at == captured_at
            assert call.billing_included_seconds == (60_000 if capture_offset_us < 0 else 120)
            checkpoint.assert_awaited_once_with(db, sub, captured_at)
            original = persisted
            sub.status = SubscriptionStatusEnum.CANCELLED
            replay = Call(id=call.id, workspace_id=call.workspace_id)
            assert await capture_call_billing(db, replay) == captured_at
            assert persisted == original
            assert replay.started_at == call.started_at
            assert replay.billing_plan_id == call.billing_plan_id
        read_clock.assert_called_once_with()
    assert sub.credit_balance == 100_000
    assert sub.cycle_bundle_seconds_used == 120
    assert sub.cycle_debit_minor == 250


@pytest.mark.parametrize("blocked_by", ["cap", "empty_bundle_and_wallet", "cancelled", "expired_unknown_hold"])
async def test_capture_refusal_keeps_start_terms_and_wallet_untouched(committed_billing_world, blocked_by):
    world = committed_billing_world
    at = utcnow()
    async with db_context() as db:
        subscription = await lock_workspace_subscription(db, world.workspace_id)
        if blocked_by == "cap":
            subscription.spend_cap = 250
            subscription.cycle_debit_minor = 250
        elif blocked_by == "empty_bundle_and_wallet":
            subscription.cycle_bundle_seconds_used = 60_000
            subscription.credit_balance = 0
        elif blocked_by == "cancelled":
            subscription.status = SubscriptionStatusEnum.CANCELLED
        else:
            subscription.current_period_end = at - RENEWAL_GRACE - timedelta(days=1)
            subscription.entitlement_hold_until = at
            subscription.entitlement_hold_reason = EntitlementHoldReasonEnum.CHARGE_OUTCOME_UNKNOWN
        balance = subscription.credit_balance
        call = Call(
            workspace_id=world.workspace_id,
            direction=CallDirectionEnum.INCOMING,
            status=CallStatusEnum.PROCESSING,
            called_number="+79990000001",
            outgoing_number="+79990000002",
            currency=CurrencyEnum.RUB,
        )
        db.add(call)
        await db.commit()
        call_id = call.id

    with patch("src.services.billing.utcnow", return_value=at):
        async with db_context() as db:
            call = await db.get(Call, call_id)
            with pytest.raises(BillingNotAllowed) as refused:
                await capture_call_billing(db, call)
            assert refused.value.reason
            await db.commit()

    async with db_context() as db:
        call = await db.get(Call, call_id)
        assert call.started_at is None
        assert call.billing_plan_id is None
        assert call.billing_cycle_start is None
        assert call.billing_included_seconds is None
        assert (await db.get(Subscription, world.subscription_id)).credit_balance == balance
        assert (await db.execute(select(func.count()).select_from(SubscriptionUsageCycle))).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(CostEvent))).scalar_one() == 0


async def test_spend_cap_does_not_alter_billing(create_subscription, create_billable_call):
    now = utcnow()
    sub = await create_subscription(
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
        spend_cap=1,
        cycle_debit_minor=0,
    )
    call = await create_billable_call(60)
    async with db_context() as db:
        subscription = await lock_workspace_subscription(db, sub.workspace_id)
        await apply_balance_delta(db, subscription, -1, BalanceReasonEnum.PHONE_RENTAL)
        await db.commit()
    cost = await price_running_total(CallUsage(call.workspace_id, call.id, 60))

    assert cost == 0


async def _settle_600s(world, call_id):
    return await settle_call_usage(CallUsage(workspace_id=world.workspace_id, call_id=call_id, seconds=600))


async def _leave_300s_of_bundle(world):
    async with db_context() as db:
        await db.execute(
            update(Subscription)
            .where(Subscription.id == world.subscription_id)
            .values(cycle_bundle_seconds_used=59_700)
        )
        await db.commit()


async def test_two_calls_settling_sequentially_cannot_both_spend_the_same_bundle(committed_billing_world):
    await _leave_300s_of_bundle(committed_billing_world)
    first = await committed_billing_world.add_completed_call(duration=600)
    second = await committed_billing_world.add_completed_call(duration=600)

    priced = [
        await _settle_600s(committed_billing_world, first),
        await _settle_600s(committed_billing_world, second),
    ]

    assert sum(priced) == 900 * 1200 // 60
    assert (await committed_billing_world.subscription()).cycle_bundle_seconds_used == 60_000


async def test_two_calls_finalizing_together_cannot_both_spend_the_same_bundle(committed_billing_world):
    await _leave_300s_of_bundle(committed_billing_world)
    first = await committed_billing_world.add_completed_call(duration=600)
    second = await committed_billing_world.add_completed_call(duration=600)

    priced = await asyncio.gather(
        _settle_600s(committed_billing_world, first),
        _settle_600s(committed_billing_world, second),
    )

    assert sum(priced) == 900 * 1200 // 60
    assert (await committed_billing_world.subscription()).cycle_bundle_seconds_used == 60_000


def test_only_the_usage_cycle_chokepoint_moves_the_cycle():
    outside = [s for s in usage_cycle_write_sites() if s.module != USAGE_CYCLE_CHOKEPOINT]

    assert report(outside) == ""


async def test_settling_the_same_call_twice_charges_once(committed_billing_world):
    sub = await committed_billing_world.subscription()
    async with db_context() as db:
        await db.execute(update(Subscription).where(Subscription.id == sub.id).values(cycle_bundle_seconds_used=60_000))
        await db.commit()
    call_id = await committed_billing_world.add_completed_call(duration=600)
    usage = CallUsage(workspace_id=committed_billing_world.workspace_id, call_id=call_id, seconds=600)

    first = await settle_call_usage(usage)
    balance_after_first = (await committed_billing_world.subscription()).credit_balance
    second = await settle_call_usage(usage)

    assert first > 0
    assert second == first
    assert (await committed_billing_world.subscription()).credit_balance == balance_after_first

    async with db_context() as db:
        charges = (
            (
                await db.execute(
                    select(CostEvent).where(
                        CostEvent.call_id == call_id,
                        CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(charges) == 1


async def _drain_to(world, credit_balance: int) -> None:
    sub = await world.subscription()
    async with db_context() as db:
        await db.execute(
            update(Subscription)
            .where(Subscription.id == sub.id)
            .values(credit_balance=credit_balance, cycle_bundle_seconds_used=60_000)
        )
        await db.commit()


@pytest.mark.parametrize("credit_balance", [0, 49_999])
@pytest.mark.parametrize("direction", [CallDirectionEnum.INCOMING, CallDirectionEnum.OUTGOING])
async def test_package_calls_do_not_warn_about_an_unused_wallet(committed_billing_world, credit_balance, direction):
    world = committed_billing_world
    async with db_context() as db:
        sub = await lock_workspace_subscription(db, world.workspace_id)
        await apply_balance_delta(db, sub, credit_balance - sub.credit_balance, BalanceReasonEnum.CALL_CHARGE, {})
        await db.commit()
    call_id = await world.add_completed_call(duration=23)
    async with db_context() as db:
        await db.execute(update(Call).where(Call.id == call_id).values(direction=direction))
        await db.commit()

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        assert await settle_call_usage(CallUsage(world.workspace_id, call_id, 23)) == 0

    notify.assert_not_awaited()
    sub = await world.subscription()
    assert sub.credit_balance == credit_balance
    assert sub.cycle_bundle_seconds_used == 23
    assert sub.low_balance_notified_at is None
    async with db_context() as db:
        sub = await lock_workspace_subscription(db, world.workspace_id)
        entitlement = await resolve_entitlement(sub)
    assert entitlement.admits
    assert entitlement.included_seconds_remaining == 60_000 - 23
    charge = next(e for e in await world.cost_events() if e.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value)
    assert charge.amount_minor == charge.detail["billed_minor"] == 0
    assert charge.detail["bundle_seconds"] == 23


async def test_an_overage_that_crosses_the_threshold_alerts_once_not_per_call(committed_billing_world):
    await _drain_to(committed_billing_world, 52_000)

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        for seconds in (600, 120):
            call_id = await committed_billing_world.add_completed_call(duration=seconds)
            await settle_call_usage(
                CallUsage(
                    workspace_id=committed_billing_world.workspace_id,
                    call_id=call_id,
                    seconds=seconds,
                )
            )

    notify.assert_awaited_once()
    sub = await committed_billing_world.subscription()
    assert sub.low_balance_notified_at is not None
    assert sub.credit_balance < 50_000


async def test_an_overage_that_stays_above_the_threshold_does_not_alert(committed_billing_world):
    await _drain_to(committed_billing_world, 500_000)

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        call_id = await committed_billing_world.add_completed_call(duration=60)
        await settle_call_usage(
            CallUsage(
                workspace_id=committed_billing_world.workspace_id,
                call_id=call_id,
                seconds=60,
            )
        )

    notify.assert_not_awaited()
    assert (await committed_billing_world.subscription()).low_balance_notified_at is None


@pytest.mark.parametrize("remaining_balance", [0, 1_000])
async def test_a_short_wallet_reports_what_was_taken_not_what_was_asked(committed_billing_world, remaining_balance):
    sub = await committed_billing_world.subscription()
    async with db_context() as db:
        await db.execute(
            update(Subscription)
            .where(Subscription.id == sub.id)
            .values(credit_balance=1_000, cycle_bundle_seconds_used=60_000)
        )
        await db.commit()
    call_id = await committed_billing_world.add_completed_call(duration=600)
    async with db_context() as db:
        sub = await lock_workspace_subscription(db, committed_billing_world.workspace_id)
        await apply_balance_delta(db, sub, remaining_balance - sub.credit_balance, BalanceReasonEnum.CALL_CHARGE, {})
        await db.commit()

    with patch("src.taskiq.tasks.billing.notify_low_balance_task.kiq", new_callable=AsyncMock) as notify:
        billed = await settle_call_usage(
            CallUsage(
                workspace_id=committed_billing_world.workspace_id,
                call_id=call_id,
                seconds=600,
            )
        )

    notify.assert_awaited_once_with(str(committed_billing_world.workspace_id))
    assert billed == remaining_balance
    assert (await committed_billing_world.subscription()).credit_balance == 0

    async with db_context() as db:
        event = (
            await db.execute(
                select(CostEvent).where(
                    CostEvent.call_id == call_id,
                    CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                )
            )
        ).scalar_one()
    assert event.amount_minor == billed
    assert event.detail["applied_minor"] == billed
    assert event.detail["billed_minor"] > billed

    replay = await settle_call_usage(
        CallUsage(
            workspace_id=committed_billing_world.workspace_id,
            call_id=call_id,
            seconds=600,
        )
    )
    assert replay == billed
    assert await settle_call_usage(CallUsage(committed_billing_world.workspace_id, call_id, 0)) == billed


async def test_duplicate_settlement_returns_the_committed_winner(committed_billing_world, monkeypatch):
    world = committed_billing_world
    async with db_context() as db:
        await db.execute(
            update(Subscription)
            .where(Subscription.id == world.subscription_id)
            .values(cycle_bundle_seconds_used=59_940)
        )
        await db.commit()
    call_id = await world.add_completed_call(duration=60)
    arrived = 0
    both_ready = asyncio.Event()

    async def contend(db, workspace_id):
        nonlocal arrived
        arrived += 1
        if arrived == 2:
            both_ready.set()
        await asyncio.wait_for(both_ready.wait(), timeout=5)
        return await lock_workspace_subscription(db, workspace_id)

    monkeypatch.setattr("src.services.billing.lock_workspace_subscription", contend)
    usage = CallUsage(world.workspace_id, call_id, 60)
    amounts = await asyncio.wait_for(asyncio.gather(settle_call_usage(usage), settle_call_usage(usage)), timeout=10)

    charges = [e for e in await world.cost_events() if e.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value]
    assert len(charges) == 1
    assert amounts == [charges[0].amount_minor, charges[0].amount_minor] == [0, 0]
    assert (await world.subscription()).cycle_bundle_seconds_used == 60_000


@pytest.mark.parametrize("currency", [CurrencyEnum.RUB, CurrencyEnum.BYN, CurrencyEnum.KZT])
async def test_late_call_uses_original_cycle_without_consuming_new_allowance_or_cap(
    db_session,
    create_subscription,
    create_billing_plan,
    create_call,
    test_user,
    currency,
):
    start = datetime(2027, 8, 1, tzinfo=UTC)
    called_at = datetime(2027, 8, 31, 23, 59, tzinfo=UTC)
    retry_at = datetime(2027, 9, 1, 0, 1, tzinfo=UTC)
    with time_machine.travel(called_at, tick=False):
        plan = await create_billing_plan(currency=currency, included_minutes=1_000, price_per_extra_minute=1_200)
        sub = await create_subscription(
            plan=plan,
            billing_anchor_day=1,
            usage_anchor_day=1,
            current_period_start=start,
            current_period_end=datetime(2028, 8, 1, tzinfo=UTC),
            cycle_bundle_seconds_used=60_000,
            cycle_debit_minor=9_000,
            credit_balance=100_000,
        )
        call = await create_call(started_at=called_at, ended_at=called_at + timedelta(seconds=60), duration=60)
        await capture_call_billing(db_session, call)
        await db_session.commit()

    with time_machine.travel(retry_at, tick=False):
        await apply_balance_delta(db_session, sub, -5_000, BalanceReasonEnum.PHONE_RENTAL, None)
        await db_session.commit()
        billed = await settle_call_usage(CallUsage(test_user.workspace_id, call.id, 60))
        await db_session.refresh(sub)

    old_cycle = (
        await db_session.execute(
            select(SubscriptionUsageCycle).where(
                SubscriptionUsageCycle.subscription_id == sub.id,
                SubscriptionUsageCycle.starts_at == start,
            )
        )
    ).scalar_one()
    charge = (
        await db_session.execute(
            select(CostEvent).where(
                CostEvent.call_id == call.id, CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value
            )
        )
    ).scalar_one()
    assert billed == 1_200
    assert old_cycle.bundle_seconds_used == 60_000
    assert old_cycle.debit_minor == 10_200
    assert sub.credit_balance == 93_800
    assert sub.cycle_bundle_seconds_used == 0
    assert sub.cycle_debit_minor == 5_000
    assert charge.currency == currency
    entry = (
        await db_session.execute(
            select(BalanceEntry).where(
                BalanceEntry.subscription_id == sub.id,
                BalanceEntry.reason == BalanceReasonEnum.CALL_CHARGE,
            )
        )
    ).scalar_one()
    assert entry.currency == currency


async def test_a_call_keeps_its_original_rate_and_shared_allowance_through_plan_change(
    db_session,
    create_subscription,
    create_billing_plan,
    create_call,
    test_user,
):
    old_plan = await create_billing_plan(included_minutes=1_000, price_per_extra_minute=1_200)
    new_plan = await create_billing_plan(included_minutes=2_000, price_per_extra_minute=600)
    sub = await create_subscription(plan=old_plan, credit_balance=100_000, cycle_bundle_seconds_used=59_940)
    first = await create_call(started_at=utcnow(), duration=120)
    await capture_call_billing(db_session, first)
    await rebase_bundle_usage(db_session, sub, 89_940)
    sub.plan_id = new_plan.id
    await db_session.flush()
    second = await create_call(started_at=utcnow(), duration=120)
    await capture_call_billing(db_session, second)
    await db_session.commit()

    quoted = await price_running_total(CallUsage(test_user.workspace_id, first.id, 120))
    first_bill = await settle_call_usage(CallUsage(test_user.workspace_id, first.id, 120))
    second_bill = await settle_call_usage(CallUsage(test_user.workspace_id, second.id, 120))
    await db_session.refresh(sub)

    assert first.billing_included_seconds == 60_000
    assert second.billing_included_seconds == 90_000
    assert first_bill == 1_200
    assert quoted == first_bill
    assert second_bill == 0
    assert sub.cycle_bundle_seconds_used == 90_120


async def test_unknown_legacy_terms_are_visible_and_never_spend_todays_bundle(
    db_session,
    create_subscription,
    create_call,
    test_user,
):
    sub = await create_subscription(credit_balance=100_000, cycle_bundle_seconds_used=10_000)
    call = await create_call(started_at=utcnow() - timedelta(days=40), duration=600)
    await db_session.commit()

    assert await settle_call_usage(CallUsage(test_user.workspace_id, call.id, 600)) == 0
    await db_session.refresh(sub)
    event = (
        await db_session.execute(
            select(CostEvent).where(
                CostEvent.call_id == call.id, CostEvent.category == CostCategoryEnum.CUSTOMER_CALL_CHARGE.value
            )
        )
    ).scalar_one()
    assert event.detail["waiver_reason"] == "missing_billing_terms"
    assert sub.credit_balance == 100_000
    assert sub.cycle_bundle_seconds_used == 10_000


async def test_checkpoint_reconciles_direct_cycle_writes_without_counting_rebase_as_consumption(
    db_session,
    create_subscription,
):
    sub = await create_subscription(cycle_bundle_seconds_used=10_000, cycle_debit_minor=1_000)
    await rebase_bundle_usage(db_session, sub, 40_000)
    await db_session.commit()
    await db_session.execute(
        update(Subscription)
        .where(Subscription.id == sub.id)
        .values(cycle_bundle_seconds_used=40_060, cycle_debit_minor=2_200)
    )
    await db_session.commit()
    await db_session.refresh(sub)

    cycle = await checkpoint_usage_cycle(db_session, sub, utcnow())
    await db_session.commit()

    assert cycle.bundle_seconds_used == 10_060
    assert cycle.bundle_adjustment_seconds == 30_000
    assert cycle.debit_minor == 2_200
