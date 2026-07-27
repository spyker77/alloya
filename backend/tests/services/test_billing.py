from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import joinedload

from src.ai.models import Unit, price_usage
from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.exolve_rental_manager import MINOR_UNITS_PER_MAJOR, _major_to_minor
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.services.billing import (
    _calculate_plan_cost,
    calculate_call_billing,
    resolve_entitlement,
)
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0


async def _count_cost_events() -> int:
    async with db_context() as db:
        result = await db.execute(select(func.count()).select_from(CostEvent))
        return result.scalar_one()


async def _get_single_cost_event() -> CostEvent:
    async with db_context() as db:
        result = await db.execute(select(CostEvent))
        return result.scalar_one()


async def test_record_cost_realtime(test_user):
    units = {
        Unit.INPUT_TEXT_TOKEN: 100,
        Unit.OUTPUT_TEXT_TOKEN: 50,
        Unit.INPUT_AUDIO_TOKEN: 200,
        Unit.OUTPUT_AUDIO_TOKEN: 100,
    }
    expected_usd = price_usage("gpt-realtime-2.1", units)

    await CostService.record_cost(
        test_user.workspace_id, None, CostCategoryEnum.REALTIME_TOKENS, "gpt-realtime-2.1", units
    )

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.REALTIME_TOKENS
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "gpt-realtime-2.1"
    assert event.workspace_id == test_user.workspace_id
    assert event.detail["usage"]["input_text_token"] == 100
    assert event.detail["provider_cost_usd"] == pytest.approx(expected_usd)
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_cost_zero_units_skipped(test_user):
    await CostService.record_cost(
        test_user.workspace_id, None, CostCategoryEnum.REALTIME_TOKENS, "gpt-realtime-2.1", {}
    )
    assert await _count_cost_events() == 0


async def test_record_chat_completion(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.SENTIMENT_ANALYSIS,
        "gpt-5.6-sol",
        500,
        100,
    )

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.SENTIMENT_ANALYSIS
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "gpt-5.6-sol"
    assert event.detail["usage"]["input_text_token"] == 500
    assert event.detail["usage"]["output_text_token"] == 100
    assert event.detail["usd_to_rub"] == USD_TO_RUB
    # gpt-5.6-sol: input_per_m=5.0, output_per_m=30.0 → (500*5.0 + 100*30.0) / 1e6 = 0.0055 USD
    assert event.amount_minor == round(0.0055 * USD_TO_RUB * 100)


async def test_record_chat_completion_zero_tokens_skipped(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.OUTCOME_CLASSIFICATION,
        "gpt-5.6-sol",
        0,
    )

    assert await _count_cost_events() == 0


async def test_record_chat_completion_extra_detail(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.OUTCOME_CLASSIFICATION,
        "gpt-5.6-sol",
        200,
        50,
        extra_detail={"original_query": "test"},
    )

    event = await _get_single_cost_event()
    assert event.detail["original_query"] == "test"
    assert event.detail["usage"]["input_text_token"] == 200
    assert event.detail["usage"]["output_text_token"] == 50
    # gpt-5.6-sol: input_per_m=5.0, output_per_m=30.0 → (200*5.0 + 50*30.0) / 1e6 = 0.0025 USD
    assert event.amount_minor == round(0.0025 * USD_TO_RUB * 100)


async def test_record_external_usd_telephony(test_user):
    await CostService.record_external_usd(
        test_user.workspace_id,
        CostCategoryEnum.TELEPHONY_VOICE,
        "exolve",
        0.042,
        detail={"call_sid": "CA123"},
    )

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.TELEPHONY_VOICE
    assert event.amount_minor == round(0.042 * USD_TO_RUB * 100)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "exolve"
    assert event.detail["call_sid"] == "CA123"
    assert event.detail["provider_cost_usd"] == 0.042
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_external_usd_zero_amount_skipped(test_user):
    await CostService.record_external_usd(test_user.workspace_id, CostCategoryEnum.TELEPHONY_SMS, "exolve", 0.0)
    assert await _count_cost_events() == 0


async def test_record_cost_none_call_id(test_user):
    await CostService.record_cost(
        test_user.workspace_id,
        None,
        CostCategoryEnum.REALTIME_TOKENS,
        "gpt-realtime-2.1",
        {Unit.OUTPUT_TEXT_TOKEN: 100},
    )

    event = await _get_single_cost_event()
    assert event.call_id is None


async def test_record_cost_with_call_id(create_call):
    call = await create_call()

    await CostService.record_cost(
        call.workspace_id,
        call.id,
        CostCategoryEnum.REALTIME_TOKENS,
        "gpt-realtime-2.1",
        {Unit.OUTPUT_TEXT_TOKEN: 200},
    )

    event = await _get_single_cost_event()
    assert event.call_id == call.id
    assert event.workspace_id == call.workspace_id


async def test_record_cost_error_logged_not_raised(monkeypatch, test_user):
    monkeypatch.setattr(
        "src.services.cost_tracking.db_context",
        MagicMock(side_effect=RuntimeError("db connection failed")),
    )
    await CostService.record_cost(
        test_user.workspace_id,
        None,
        CostCategoryEnum.REALTIME_TOKENS,
        "gpt-realtime-2.1",
        {Unit.OUTPUT_TEXT_TOKEN: 100},
    )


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
            "gpt-5.6-sol",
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


async def test_call_billing_trial_no_usage_is_free(test_user):
    cost = await calculate_call_billing(test_user.workspace_id, 60)
    assert cost == 0


async def test_call_billing_trial_overage_is_zero_kopecks(create_call, test_user):
    # Consume ~45 minutes of the 60-minute trial cap.
    await create_call(duration=2700)
    cost = await calculate_call_billing(test_user.workspace_id, 600)
    assert cost == 0


async def test_call_billing_paid_plan_partial_overage(create_subscription, create_call, test_user):
    # Default ``test_billing_plan``: 1000 included minutes, 1200 kopecks/min.
    await create_subscription()
    await create_call(duration=59_000)  # 1000 min = 60_000s; 1000s of included remain.
    cost = await calculate_call_billing(test_user.workspace_id, 1_500)
    # billable = 1500 - 1000 = 500s; cost = 500 * 1200 // 60 = 10_000 kopecks.
    assert cost == 10_000


async def test_call_billing_zero_duration(test_user):
    cost = await calculate_call_billing(test_user.workspace_id, 0)
    assert cost == 0


async def test_call_billing_negative_duration(test_user):
    cost = await calculate_call_billing(test_user.workspace_id, -10)
    assert cost == 0


async def test_call_billing_no_subscription_charges_zero(test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    # No subscription is a data-integrity anomaly — bill 0 (customer-favorable), not a flat rate.
    cost = await calculate_call_billing(test_user.workspace_id, 60)
    assert cost == 0


async def test_call_billing_db_error_fails_customer_favorable(monkeypatch, test_user):
    # A transient error must never bill an in-bundle call at the full rate — charge 0 and alert.
    monkeypatch.setattr(
        "src.services.billing.db_context",
        MagicMock(side_effect=RuntimeError("db connection failed")),
    )
    cost = await calculate_call_billing(test_user.workspace_id, 60)
    assert cost == 0


@pytest.mark.parametrize(
    "billable_seconds,price_per_extra_minute_minor,expected",
    [
        # Everything in kopecks; floor-divides by 60 so we never bill
        # fractional kopecks.
        (0, 1200, 0),
        (-10, 1200, 0),
        # 60s at 1200 kopecks/min → 1200 kopecks (= 12.00 RUB)
        (60, 1200, 1200),
        # 30s at 1200 kopecks/min → 600 kopecks
        (30, 1200, 600),
        # 120s at 1000 kopecks/min → 2000 kopecks
        (120, 1000, 2000),
        # 90s at 800 kopecks/min → 1200 kopecks
        (90, 800, 1200),
        # 1s at 1200 kopecks/min → 1200 // 60 = 20 kopecks
        (1, 1200, 20),
    ],
)
def test_calculate_plan_cost(billable_seconds, price_per_extra_minute_minor, expected):
    result = _calculate_plan_cost(billable_seconds, price_per_extra_minute_minor)
    assert result == expected


async def test_plan_billing_all_included(create_subscription, test_user):
    await create_subscription()
    cost = await calculate_call_billing(test_user.workspace_id, 300)
    assert cost == 0


async def test_plan_billing_all_included_max(create_subscription, test_user):
    await create_subscription()
    # 1,000 included minutes = 60,000 seconds.
    cost = await calculate_call_billing(test_user.workspace_id, 60_000)
    assert cost == 0


async def test_plan_billing_partial_overage(create_subscription, create_call, test_user):
    await create_subscription()
    # Use 59,000 seconds first (leaving 1,000s of included time).
    await create_call(duration=59_000)

    # New call: 1,500s → 1,000s free + 500s billed at 1,200 kopecks/min.
    cost = await calculate_call_billing(test_user.workspace_id, 1_500)
    # billable = 1500 - 1000 = 500s; cost = 500 * 1200 // 60 = 10_000 kopecks (= 100 RUB).
    assert cost == 10_000


async def test_plan_billing_full_overage(create_subscription, create_call, test_user):
    await create_subscription()
    # Exhaust all 60,000 seconds of included time.
    await create_call(duration=60_000)

    # New call: 120s, all billed at 1,200 kopecks/min.
    cost = await calculate_call_billing(test_user.workspace_id, 120)
    # billable = 120s; cost = 120 * 1200 // 60 = 2400 kopecks (= 24 RUB).
    assert cost == 2400


async def test_plan_billing_period_scoping(create_subscription, create_call, test_user):
    now = utcnow()
    # Create subscription with a narrow period (today only).
    await create_subscription(
        current_period_start=now - timedelta(hours=12),
        current_period_end=now + timedelta(hours=12),
    )

    # Create a call OUTSIDE the billing period (2 days ago) — should NOT count.
    await create_call(duration=59_000, created_at=now - timedelta(days=2))

    # New call within period: should have full included minutes available.
    cost = await calculate_call_billing(test_user.workspace_id, 300)
    assert cost == 0


async def test_plan_billing_different_rate(create_billing_plan, create_subscription, create_call, test_user):
    now = utcnow()
    oasis_plan = await create_billing_plan(
        name="Oasis",
        slug="oasis-billing-test",
        tier="oasis",
        monthly_price=9_900_000,
        yearly_price=99_000_000,
        currency=CurrencyEnum.RUB,
        included_minutes=100,  # low for easy testing
        price_per_extra_minute=800,
        is_active=True,
        sort_order=2,
    )

    await create_subscription(
        plan=oasis_plan,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
    )

    # Use all included (100 min = 6,000s).
    await create_call(duration=6_000)

    # New call: 60s at 800 kopecks/min → 60 * 800 // 60 = 800 kopecks (= 8 RUB).
    cost = await calculate_call_billing(test_user.workspace_id, 60)
    assert cost == 800


async def test_plan_billing_past_due_gets_no_bundle(create_subscription, test_user, test_billing_plan):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
        credit_balance=100_000,
    )

    cost = await calculate_call_billing(test_user.workspace_id, 300)

    assert cost == 300 * test_billing_plan.price_per_extra_minute // 60
    assert cost > 0


async def test_plan_billing_cancelled_subscription_charges_zero(create_subscription, test_user):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.CANCELLED,
        current_period_start=now - timedelta(days=31),
        current_period_end=now - timedelta(days=1),
        cancelled_at=now - timedelta(days=1),
    )

    cost = await calculate_call_billing(test_user.workspace_id, 60)
    assert cost == 0  # no active-like sub → customer-favorable 0


async def test_plan_billing_long_expired_cancelled_subscription_charges_zero(create_subscription, test_user):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.CANCELLED,
        current_period_start=now - timedelta(days=60),
        current_period_end=now - timedelta(days=30),
    )

    cost = await calculate_call_billing(test_user.workspace_id, 60)
    assert cost == 0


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
        (1, 990, 16),  # floor of 16.5 — never over-charge by a fractional unit
    ],
)
def test_calculate_plan_cost_is_currency_agnostic(
    billable_seconds: int, price_per_minute_minor: int, expected_minor: int
):
    assert _calculate_plan_cost(billable_seconds, price_per_minute_minor) == expected_minor


async def test_current_call_is_excluded_from_its_own_bundle(create_subscription, create_call, test_user):
    await create_subscription()
    await create_call(duration=59_700)  # 300s of the 60_000s bundle remain
    current = await create_call(duration=600)  # the call being finalized, already COMPLETED in the DB

    priced = await calculate_call_billing(test_user.workspace_id, 600, call_id=current.id)
    double_counted = await calculate_call_billing(test_user.workspace_id, 600)  # id omitted → the old behaviour

    assert priced == 6_000  # 300s in-bundle free + 300s overage → 300 * 1200 // 60
    assert double_counted == 12_000  # counts the call against itself: all 600s billed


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
            "current_period_start": now - timedelta(days=1),
            "current_period_end": now - timedelta(days=1),  # not paid-through → falls to the balance branch
            "credit_balance": 100_000,
        }
    else:
        raise AssertionError(state)
    sub = await create_subscription(**base, **overrides)
    # resolve_entitlement reads subscription.plan (lazy="raise"); prod eager-loads it, so mirror that here.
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
        period_debit_minor=50_000,
    )

    entitlement = await resolve_entitlement(sub)

    assert entitlement.admits is False, f"cap escaped in state={state}"
    assert entitlement.blocked_i18n_key == "billing_blocked_spend_cap"


@pytest.mark.parametrize("state", ["trialing", "active_paid", "past_due_balance"])
async def test_spend_cap_admits_when_under_the_cap(create_subscription, db_session, state):
    sub = await _admitting_subscription(
        create_subscription,
        db_session,
        state,
        spend_cap=50_000,
        period_debit_minor=49_999,
    )

    assert (await resolve_entitlement(sub)).admits is True


@pytest.mark.parametrize("state", ["trialing", "active_paid", "past_due_balance"])
async def test_no_cap_admits_regardless_of_spend(create_subscription, db_session, state):
    sub = await _admitting_subscription(
        create_subscription,
        db_session,
        state,
        spend_cap=None,
        period_debit_minor=10_000_000,
    )

    assert (await resolve_entitlement(sub)).admits is True


async def test_spend_cap_does_not_alter_billing(create_subscription, create_call, test_user, test_billing_plan):
    now = utcnow()
    await create_subscription(
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
        spend_cap=1,  # already exceeded by any spend
        period_debit_minor=1_000_000,
    )
    cost = await calculate_call_billing(test_user.workspace_id, 60)  # well within included minutes

    assert cost == 0  # bundle discount preserved; the cap did not force full-rate billing
