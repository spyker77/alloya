from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.models.cost_event import CostEvent
from src.services.cost_tracking import COST_PRECISION, USD_TO_RUB, CostService
from src.utils.time_utils import utcnow

# A model known to exist in MODEL_REGISTRY with non-zero input/output pricing.
# Using the chat-model entries so ``compute_chat_cost`` returns a real number.
_CHAT_MODEL = "gpt-4o"  # input=2.50 USD/M, output=10.00 USD/M

# A realtime model used only as an opaque tag in detail — no pricing lookup.
_REALTIME_MODEL = "gpt-realtime-1.5"


async def test_record_realtime_tokens_writes_cost_event(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    cost_details = {
        "price_total_usd": 0.042,
        "price_text_usd": 0.010,
        "price_audio_usd": 0.032,
        "tokens": {"input_text": 100, "input_audio": 500, "output_text": 50, "output_audio": 200},
    }
    await CostService.record_realtime_tokens(test_user.workspace_id, call.id, cost_details, _REALTIME_MODEL)

    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call.id, CostEvent.category == CostCategoryEnum.REALTIME_TOKENS)
    )
    event = result.scalar_one()
    assert event.amount == pytest.approx(round(0.042 * USD_TO_RUB, COST_PRECISION))
    assert event.currency == CurrencyEnum.RUB
    assert event.source == _REALTIME_MODEL
    assert event.detail["tokens"] == cost_details["tokens"]
    assert event.detail["provider_cost_usd"] == pytest.approx(0.042)
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_realtime_tokens_skips_when_zero_cost(create_call, test_user, db_session, caplog):
    call = await create_call()
    await db_session.commit()

    cost_details = {
        "price_total_usd": 0.0,
        "tokens": {"input_text": 10, "input_audio": 0, "output_text": 5, "output_audio": 0},
    }
    with caplog.at_level("WARNING"):
        await CostService.record_realtime_tokens(test_user.workspace_id, call.id, cost_details, _REALTIME_MODEL)

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None
    assert any("Zero cost" in r.message and _REALTIME_MODEL in r.message for r in caplog.records)


async def test_record_realtime_tokens_swallows_missing_key(create_call, test_user, db_session, caplog):
    call = await create_call()
    await db_session.commit()

    bad_details = {"tokens": {"input_text": 1, "input_audio": 0, "output_text": 0, "output_audio": 0}}
    with caplog.at_level("WARNING"):
        await CostService.record_realtime_tokens(test_user.workspace_id, call.id, bad_details, _REALTIME_MODEL)

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None
    assert any("Failed to record realtime token cost" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "category",
    [
        CostCategoryEnum.OUTCOME_CLASSIFICATION,
        CostCategoryEnum.SENTIMENT_ANALYSIS,
        CostCategoryEnum.TIME_PARSING,
        CostCategoryEnum.SELF_LEARNING,
        CostCategoryEnum.PLAYGROUND,
    ],
)
async def test_record_chat_completion_writes_per_category(category, create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_chat_completion(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=category,
        model=_CHAT_MODEL,
        input_tokens=1_000,
        output_tokens=500,
    )

    # gpt-4o: 1000 * 2.50/M + 500 * 10/M = 0.0025 + 0.005 = 0.0075 USD
    expected_usd = 0.0075
    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call.id, CostEvent.category == category)
    )
    event = result.scalar_one()
    assert event.amount == pytest.approx(round(expected_usd * USD_TO_RUB, COST_PRECISION))
    assert event.source == _CHAT_MODEL
    assert event.detail["input_tokens"] == 1_000
    assert event.detail["output_tokens"] == 500


async def test_record_chat_completion_merges_extra_detail(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_chat_completion(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.SELF_LEARNING,
        model=_CHAT_MODEL,
        input_tokens=100,
        output_tokens=50,
        extra_detail={"reflection_kind": "guideline", "iteration": 2},
    )

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    event = result.scalar_one()
    assert event.detail["reflection_kind"] == "guideline"
    assert event.detail["iteration"] == 2
    assert event.detail["input_tokens"] == 100  # base fields preserved


async def test_record_chat_completion_swallows_unknown_model(create_call, test_user, db_session, caplog):
    call = await create_call()
    await db_session.commit()

    with caplog.at_level("WARNING"):
        await CostService.record_chat_completion(
            workspace_id=test_user.workspace_id,
            call_id=call.id,
            category=CostCategoryEnum.PLAYGROUND,
            model="gpt-does-not-exist",
            input_tokens=100,
            output_tokens=50,
        )

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None
    assert any("Failed to record playground cost" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "method_name,category,has_call",
    [
        ("record_telephony", CostCategoryEnum.TELEPHONY_VOICE, True),
        ("record_telephony", CostCategoryEnum.TELEPHONY_SMS, True),
        ("record_knowledge_cost", CostCategoryEnum.WEBSITE_CRAWL, False),
        ("record_knowledge_cost", CostCategoryEnum.DOCUMENT_EXTRACTION, False),
        ("record_knowledge_cost", CostCategoryEnum.EMBEDDING, False),
    ],
)
async def test_record_amount_converts_usd_to_rub(method_name, category, has_call, create_call, test_user, db_session):
    call = await create_call() if has_call else None
    await db_session.commit()

    amount_usd = 0.123
    method = getattr(CostService, method_name)
    kwargs = {
        "workspace_id": test_user.workspace_id,
        "category": category,
        "provider": "test-provider",
        "amount": amount_usd,
        "detail": {"trace": "x"},
    }
    if has_call:
        kwargs["call_id"] = call.id
    await method(**kwargs)

    result = await db_session.execute(
        select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id, CostEvent.category == category)
    )
    event = result.scalar_one()
    assert event.amount == pytest.approx(round(amount_usd * USD_TO_RUB, COST_PRECISION))
    assert event.source == "test-provider"
    assert event.detail["trace"] == "x"
    assert event.detail["provider_cost_usd"] == pytest.approx(amount_usd)
    # Knowledge costs are workspace-scoped and must not reference a call.
    assert (event.call_id is None) is (not has_call)


@pytest.mark.parametrize("amount", [0.0, -0.5])
async def test_record_telephony_skips_non_positive(amount, create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_telephony(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        provider="twilio",
        amount=amount,
    )

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None


@pytest.mark.parametrize("amount", [0.0, -0.01])
async def test_record_knowledge_cost_skips_non_positive(amount, test_user, db_session):
    await CostService.record_knowledge_cost(
        workspace_id=test_user.workspace_id,
        category=CostCategoryEnum.EMBEDDING,
        provider="openai",
        amount=amount,
    )

    result = await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id))
    assert result.scalar_one_or_none() is None


async def test_aggregate_workspace_costs_groups_by_category(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_telephony(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        provider="twilio",
        amount=0.10,
    )
    await CostService.record_telephony(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        provider="twilio",
        amount=0.20,
    )
    await CostService.record_knowledge_cost(
        workspace_id=test_user.workspace_id,
        category=CostCategoryEnum.EMBEDDING,
        provider="openai",
        amount=0.05,
    )

    agg = await CostService.aggregate_workspace_costs(test_user.workspace_id)

    # Two TELEPHONY_VOICE rows should sum; EMBEDDING stays separate.
    assert agg[CostCategoryEnum.TELEPHONY_VOICE.value] == pytest.approx(
        round(0.30 * USD_TO_RUB, COST_PRECISION), rel=1e-3
    )
    assert agg[CostCategoryEnum.EMBEDDING.value] == pytest.approx(round(0.05 * USD_TO_RUB, COST_PRECISION), rel=1e-3)


async def test_aggregate_workspace_costs_respects_period_bounds(create_call, test_user, db_session):
    call = await create_call()

    now = utcnow()
    old_event = CostEvent(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        amount=100.0,
        currency=CurrencyEnum.RUB,
        source="twilio",
        created_at=now - timedelta(days=30),
    )
    recent_event = CostEvent(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        amount=50.0,
        currency=CurrencyEnum.RUB,
        source="twilio",
        created_at=now - timedelta(hours=1),
    )
    db_session.add_all([old_event, recent_event])
    await db_session.commit()

    # No bounds → both rows.
    full = await CostService.aggregate_workspace_costs(test_user.workspace_id)
    assert full[CostCategoryEnum.TELEPHONY_VOICE.value] == pytest.approx(150.0)

    # Period that includes only the recent row.
    scoped = await CostService.aggregate_workspace_costs(
        test_user.workspace_id,
        period_start=now - timedelta(days=1),
        period_end=now + timedelta(minutes=1),
    )
    assert scoped[CostCategoryEnum.TELEPHONY_VOICE.value] == pytest.approx(50.0)


async def test_aggregate_workspace_costs_empty_returns_empty_dict(test_user):
    agg = await CostService.aggregate_workspace_costs(uuid4())
    assert agg == {}
