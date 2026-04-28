from datetime import timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import delete, func, select

from src.enums.billing import CostCategoryEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.infrastructure.db import db_context
from src.infrastructure.numbers.voximplant_rental_manager import _MINOR_UNITS_PER_MAJOR, _major_to_minor
from src.models.billing import Subscription
from src.models.cost_event import CostEvent
from src.services.billing import (
    RATES_PER_MINUTE_MINOR,
    _calculate_plan_cost,
    calculate_billable_cost,
    calculate_call_billing,
)
from src.services.cost_tracking import USD_TO_RUB, CostService
from src.utils.time_utils import utcnow


async def _count_cost_events() -> int:
    async with db_context() as db:
        result = await db.execute(select(func.count()).select_from(CostEvent))
        return result.scalar_one()


async def _get_single_cost_event() -> CostEvent:
    async with db_context() as db:
        result = await db.execute(select(CostEvent))
        return result.scalar_one()


@pytest.mark.parametrize(
    "duration,currency,expected",
    [
        # All expected values are kopecks (integer minor units). The rate
        # is 990 kopecks/min, so cost = duration * 990 // 60 (rounded
        # toward zero — we never over-charge by a partial kopeck).
        (0, CurrencyEnum.RUB, 0),
        (-5, CurrencyEnum.RUB, 0),
        (1, CurrencyEnum.RUB, 16),  # 1s * 990 // 60 = 16 (floor of 16.5)
        (60, CurrencyEnum.RUB, 990),  # exactly 1 minute
        (90, CurrencyEnum.RUB, 1485),  # 1.5 minutes
        (3600, CurrencyEnum.RUB, 59_400),  # 1 hour
        (0.5, CurrencyEnum.RUB, 8),  # 0.5s * 990 // 60 = 8 kopecks (floor of 8.25)
    ],
)
def test_calculate_billable_cost(duration, currency, expected):
    result = calculate_billable_cost(duration, currency)
    assert result == expected


def test_calculate_billable_cost_returns_int():
    result = calculate_billable_cost(60, CurrencyEnum.RUB)
    assert isinstance(result, int)


async def test_record_realtime_tokens(test_user):
    cost_details = {
        "price_total_usd": 0.05,
        "price_text_usd": 0.01,
        "price_audio_usd": 0.04,
        "tokens": {"input_text": 100, "output_text": 50, "input_audio": 200, "output_audio": 100},
    }

    await CostService.record_realtime_tokens(test_user.workspace_id, None, cost_details, "gpt-realtime-1.5")

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.REALTIME_TOKENS
    assert event.amount == pytest.approx(0.05 * USD_TO_RUB)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "gpt-realtime-1.5"
    assert event.workspace_id == test_user.workspace_id
    assert event.detail["tokens"]["input_text"] == 100
    assert event.detail["text_cost_usd"] == 0.01
    assert event.detail["audio_cost_usd"] == 0.04
    assert event.detail["provider_cost_usd"] == 0.05
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_realtime_tokens_zero_cost_skipped(test_user):
    cost_details = {"price_total_usd": 0, "tokens": {}}
    await CostService.record_realtime_tokens(test_user.workspace_id, None, cost_details, "gpt-realtime-1.5")
    assert await _count_cost_events() == 0


async def test_record_chat_completion(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.SENTIMENT_ANALYSIS,
        "gpt-5.4",
        500,
        100,
    )

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.SENTIMENT_ANALYSIS
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "gpt-5.4"
    assert event.detail["input_tokens"] == 500
    assert event.detail["output_tokens"] == 100
    assert event.detail["usd_to_rub"] == USD_TO_RUB
    # gpt-5.4: input_per_m=2.50, output_per_m=15.0 → (500*2.50 + 100*15.0) / 1e6 = 0.002750 USD
    assert event.amount == pytest.approx(0.002750 * USD_TO_RUB)


async def test_record_chat_completion_zero_tokens_skipped(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.EMBEDDING,
        "text-embedding-3-small",
        0,
    )

    assert await _count_cost_events() == 0


async def test_record_chat_completion_extra_detail(test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.EMBEDDING,
        "text-embedding-3-small",
        200,
        50,
        extra_detail={"original_query": "test"},
    )

    event = await _get_single_cost_event()
    assert event.detail["original_query"] == "test"
    assert event.detail["input_tokens"] == 200
    assert event.detail["output_tokens"] == 50
    # text-embedding-3-small: input_per_m=0.02, output_per_m=0.0 → (200*0.02 + 50*0.0) / 1e6 = 0.000004 USD
    assert event.amount == pytest.approx(0.000004 * USD_TO_RUB)


async def test_record_telephony(test_user):
    await CostService.record_telephony(
        test_user.workspace_id,
        None,
        CostCategoryEnum.TELEPHONY_VOICE,
        "twilio",
        0.042,
        detail={"call_sid": "CA123"},
    )

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.TELEPHONY_VOICE
    assert event.amount == pytest.approx(0.042 * USD_TO_RUB)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "twilio"
    assert event.detail["call_sid"] == "CA123"
    assert event.detail["provider_cost_usd"] == 0.042
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_telephony_zero_amount_skipped(test_user):
    await CostService.record_telephony(test_user.workspace_id, None, CostCategoryEnum.TELEPHONY_SMS, "twilio", 0.0)
    assert await _count_cost_events() == 0


async def test_record_realtime_tokens_none_call_id(test_user):
    await CostService.record_realtime_tokens(
        test_user.workspace_id,
        None,
        {"price_total_usd": 0.01, "tokens": {}},
        "gpt-realtime-1.5",
    )

    event = await _get_single_cost_event()
    assert event.call_id is None


async def test_record_realtime_tokens_with_call_id(create_call):
    call = await create_call()

    await CostService.record_realtime_tokens(
        call.workspace_id,
        call.id,
        {"price_total_usd": 0.02, "tokens": {}},
        "gpt-realtime-1.5",
    )

    event = await _get_single_cost_event()
    assert event.call_id == call.id
    assert event.workspace_id == call.workspace_id


@patch("src.services.billing.db_context", side_effect=RuntimeError("db connection failed"))
async def test_record_realtime_tokens_error_logged_not_raised(_mock_db_ctx, test_user):
    await CostService.record_realtime_tokens(
        test_user.workspace_id,
        None,
        {"price_total_usd": 0.05, "tokens": {}},
        "gpt-realtime-1.5",
    )


@patch("src.services.billing.db_context", side_effect=RuntimeError("db connection failed"))
async def test_record_chat_completion_error_logged_not_raised(_mock_db_ctx, test_user):
    await CostService.record_chat_completion(
        test_user.workspace_id,
        None,
        CostCategoryEnum.PLAYGROUND,
        "gpt-4o",
        100,
        50,
    )


@patch("src.services.billing.db_context", side_effect=RuntimeError("db connection failed"))
async def test_record_telephony_error_logged_not_raised(_mock_db_ctx, test_user):
    await CostService.record_telephony(test_user.workspace_id, None, CostCategoryEnum.TELEPHONY_VOICE, "twilio", 0.05)


async def test_record_knowledge_cost(test_user):
    await CostService.record_knowledge_cost(
        test_user.workspace_id,
        CostCategoryEnum.DOCUMENT_EXTRACTION,
        "mistral-ocr-latest",
        0.018,
        detail={"document_id": "abc-123", "pages": 9, "content_type": "application/pdf"},
    )

    event = await _get_single_cost_event()
    assert event.category == CostCategoryEnum.DOCUMENT_EXTRACTION
    assert event.amount == pytest.approx(0.018 * USD_TO_RUB)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == "mistral-ocr-latest"
    assert event.call_id is None
    assert event.detail["document_id"] == "abc-123"
    assert event.detail["pages"] == 9
    assert event.detail["provider_cost_usd"] == 0.018
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_knowledge_cost_zero_amount_skipped(test_user):
    await CostService.record_knowledge_cost(
        test_user.workspace_id,
        CostCategoryEnum.WEBSITE_CRAWL,
        "firecrawl",
        0.0,
    )
    assert await _count_cost_events() == 0


@patch("src.services.billing.db_context", side_effect=RuntimeError("db connection failed"))
async def test_record_knowledge_cost_error_logged_not_raised(_mock_db_ctx, test_user):
    await CostService.record_knowledge_cost(
        test_user.workspace_id,
        CostCategoryEnum.DOCUMENT_EXTRACTION,
        "llamaparse",
        0.03,
    )


# calculate_call_billing — every workspace now carries exactly one
# Subscription row (TRIALING from signup), so billing always goes through
# the plan branch. The fixture ``test_user`` comes with a trial sub that has
# ``included_minutes=50``, ``price_per_extra_minute=0``; we use
# ``create_subscription`` to swap that for other shapes per test.
async def test_call_billing_trial_no_usage_is_free(test_user):
    cost = await calculate_call_billing(test_user.workspace_id, 60, CurrencyEnum.RUB)
    assert cost == 0


async def test_call_billing_trial_overage_is_zero_kopecks(create_call, test_user):
    # Consume ~45 minutes of the 50-minute trial cap.
    await create_call(duration=2700)
    cost = await calculate_call_billing(test_user.workspace_id, 600, CurrencyEnum.RUB)
    assert cost == 0


async def test_call_billing_paid_plan_partial_overage(create_subscription, create_call, test_user):
    # Default ``test_billing_plan``: 1000 included minutes, 1200 kopecks/min.
    await create_subscription()
    await create_call(duration=59_000)  # 1000 min = 60_000s; 1000s of included remain.
    cost = await calculate_call_billing(test_user.workspace_id, 1_500, CurrencyEnum.RUB)
    # billable = 1500 - 1000 = 500s; cost = 500 * 1200 // 60 = 10_000 kopecks.
    assert cost == 10_000


async def test_call_billing_zero_duration(test_user):
    cost = await calculate_call_billing(test_user.workspace_id, 0, CurrencyEnum.RUB)
    assert cost == 0


async def test_call_billing_negative_duration(test_user):
    cost = await calculate_call_billing(test_user.workspace_id, -10, CurrencyEnum.RUB)
    assert cost == 0


async def test_call_billing_no_subscription_falls_back_to_flat_rate(test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    cost = await calculate_call_billing(test_user.workspace_id, 60, CurrencyEnum.RUB)
    assert cost == calculate_billable_cost(60, CurrencyEnum.RUB)


@patch("src.services.billing.db_context", side_effect=RuntimeError("db connection failed"))
async def test_call_billing_db_error_falls_back_to_full_rate(_mock_db_ctx, test_user):
    cost = await calculate_call_billing(test_user.workspace_id, 60, CurrencyEnum.RUB)
    assert cost == calculate_billable_cost(60, CurrencyEnum.RUB)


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
    cost = await calculate_call_billing(test_user.workspace_id, 300, CurrencyEnum.RUB)
    assert cost == 0


async def test_plan_billing_all_included_max(create_subscription, test_user):
    await create_subscription()
    # 1,000 included minutes = 60,000 seconds.
    cost = await calculate_call_billing(test_user.workspace_id, 60_000, CurrencyEnum.RUB)
    assert cost == 0


async def test_plan_billing_partial_overage(create_subscription, create_call, test_user):
    await create_subscription()
    # Use 59,000 seconds first (leaving 1,000s of included time).
    await create_call(duration=59_000)

    # New call: 1,500s → 1,000s free + 500s billed at 1,200 kopecks/min.
    cost = await calculate_call_billing(test_user.workspace_id, 1_500, CurrencyEnum.RUB)
    # billable = 1500 - 1000 = 500s; cost = 500 * 1200 // 60 = 10_000 kopecks (= 100 RUB).
    assert cost == 10_000


async def test_plan_billing_full_overage(create_subscription, create_call, test_user):
    await create_subscription()
    # Exhaust all 60,000 seconds of included time.
    await create_call(duration=60_000)

    # New call: 120s, all billed at 1,200 kopecks/min.
    cost = await calculate_call_billing(test_user.workspace_id, 120, CurrencyEnum.RUB)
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
    cost = await calculate_call_billing(test_user.workspace_id, 300, CurrencyEnum.RUB)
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
    cost = await calculate_call_billing(test_user.workspace_id, 60, CurrencyEnum.RUB)
    assert cost == 800


async def test_plan_billing_past_due_subscription(create_subscription, test_user):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_start=now - timedelta(days=1),
        current_period_end=now + timedelta(days=29),
    )

    # Within included minutes → cost = 0.
    cost = await calculate_call_billing(test_user.workspace_id, 300, CurrencyEnum.RUB)
    assert cost == 0


async def test_plan_billing_cancelled_subscription_falls_to_flat_rate(create_subscription, test_user):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.CANCELLED,
        current_period_start=now - timedelta(days=31),
        current_period_end=now - timedelta(days=1),
        cancelled_at=now - timedelta(days=1),
    )

    cost = await calculate_call_billing(test_user.workspace_id, 60, CurrencyEnum.RUB)
    assert cost == calculate_billable_cost(60, CurrencyEnum.RUB)


async def test_plan_billing_long_expired_cancelled_subscription_falls_to_flat_rate(create_subscription, test_user):
    now = utcnow()
    await create_subscription(
        status=SubscriptionStatusEnum.CANCELLED,
        current_period_start=now - timedelta(days=60),
        current_period_end=now - timedelta(days=30),
    )

    cost = await calculate_call_billing(test_user.workspace_id, 60, CurrencyEnum.RUB)
    assert cost == calculate_billable_cost(60, CurrencyEnum.RUB)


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
    assert _MINOR_UNITS_PER_MAJOR == 100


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


def test_calculate_billable_cost_requires_currency_to_be_in_rate_table():
    # Pre-launch in BY/KZ this assertion flips — populating the dict is the
    # explicit go-live step. Catching the gap here beats discovering a
    # placeholder rate in production.
    assert CurrencyEnum.RUB in RATES_PER_MINUTE_MINOR
    assert CurrencyEnum.BYN not in RATES_PER_MINUTE_MINOR
    assert CurrencyEnum.KZT not in RATES_PER_MINUTE_MINOR
