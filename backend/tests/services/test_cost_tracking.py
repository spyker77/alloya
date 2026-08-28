from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.ai.models import SYNTHESIS_MODEL, Unit, price_usage, synthesis_requests
from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.models.cost_event import CostEvent
from src.services.cost_tracking import CostService
from src.utils.time_utils import utcnow

# Mirrors TEST_USD_TO_RUB seeded into Redis by the autouse _seed_fx_rate fixture in conftest.
USD_TO_RUB = 77.0

_CHAT_MODEL = "gpt-5.6-sol"  # input=5.00 USD/M, output=30.00 USD/M
_REALTIME_MODEL = "gpt-realtime-2.1"  # OpenAI realtime (audio billed per token)
_YANDEX_REALTIME = "speech-realtime-260528"  # Yandex realtime (audio billed per second)


async def test_record_cost_realtime_token_billed(create_call, test_user, db_session):
    # OpenAI realtime: audio billed per token. Raw units are stored for re-pricing.
    call = await create_call()
    await db_session.commit()

    units = {
        Unit.INPUT_TEXT_TOKEN: 100,
        Unit.OUTPUT_TEXT_TOKEN: 50,
        Unit.INPUT_AUDIO_TOKEN: 500,
        Unit.OUTPUT_AUDIO_TOKEN: 200,
    }
    expected_usd = price_usage(_REALTIME_MODEL, units)
    await CostService.record_cost(
        test_user.workspace_id, call.id, CostCategoryEnum.REALTIME_TOKENS, _REALTIME_MODEL, units
    )

    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call.id, CostEvent.category == CostCategoryEnum.REALTIME_TOKENS)
    )
    event = result.scalar_one()
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == _REALTIME_MODEL
    assert event.detail["usage"]["input_text_token"] == 100
    assert event.detail["usage"]["output_audio_token"] == 200
    assert event.detail["provider_cost_usd"] == pytest.approx(expected_usd)
    assert event.detail["usd_to_rub"] == USD_TO_RUB


async def test_record_cost_yandex_realtime_additive(create_call, test_user, db_session):
    # Yandex realtime: same path, but priced as text tokens + audio SECONDS (additive).
    call = await create_call()
    await db_session.commit()

    units = {Unit.OUTPUT_TEXT_TOKEN: 1_000, Unit.INPUT_AUDIO_SECOND: 10.0, Unit.OUTPUT_AUDIO_SECOND: 4.0}
    expected_rub = price_usage(_YANDEX_REALTIME, units)
    await CostService.record_cost(
        test_user.workspace_id, call.id, CostCategoryEnum.REALTIME_TOKENS, _YANDEX_REALTIME, units
    )

    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call.id, CostEvent.category == CostCategoryEnum.REALTIME_TOKENS)
    )
    event = result.scalar_one()
    assert event.amount_minor == round(expected_rub * 100)
    assert event.source == _YANDEX_REALTIME
    assert event.detail["usage"]["input_audio_second"] == 10.0
    assert event.detail["usage"]["output_text_token"] == 1_000
    # Token component is real, not dropped — compare ₽ to ₽, the detail field is USD.
    assert expected_rub > price_usage(_YANDEX_REALTIME, {Unit.INPUT_AUDIO_SECOND: 10.0})


@pytest.mark.parametrize(
    "model,units,expected_log",
    [
        # All-zero usage → silent skip (no event, no warning).
        (_REALTIME_MODEL, {Unit.INPUT_TEXT_TOKEN: 0, Unit.OUTPUT_TEXT_TOKEN: 0}, None),
        # Positive usage the model doesn't price (audio-seconds on an OpenAI model) → warn.
        (_REALTIME_MODEL, {Unit.INPUT_AUDIO_SECOND: 30.0}, "Zero cost"),
        # Unknown model → price_usage raises KeyError, swallowed and logged.
        ("model-does-not-exist", {Unit.OUTPUT_TEXT_TOKEN: 100}, "Failed to record"),
    ],
)
async def test_record_cost_writes_no_event(model, units, expected_log, create_call, test_user, db_session, caplog):
    call = await create_call()
    await db_session.commit()

    with caplog.at_level("WARNING"):
        await CostService.record_cost(test_user.workspace_id, call.id, CostCategoryEnum.REALTIME_TOKENS, model, units)

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None
    warned = [r.message for r in caplog.records if "Zero cost" in r.message or "Failed to record" in r.message]
    if expected_log is None:
        assert not warned
    else:
        assert any(expected_log in m for m in warned)


@pytest.mark.parametrize(
    "category",
    [
        CostCategoryEnum.POST_CALL_ANALYSIS,
        CostCategoryEnum.POST_CALL_ANALYSIS,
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

    # gpt-5.6-sol: 1000 * 5.0/M + 500 * 30/M = 0.005 + 0.015 = 0.020 USD
    expected_usd = 0.020
    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call.id, CostEvent.category == category)
    )
    event = result.scalar_one()
    assert event.amount_minor == round(expected_usd * USD_TO_RUB * 100)
    assert event.source == _CHAT_MODEL
    assert event.detail["usage"]["input_text_token"] == 1_000
    assert event.detail["usage"]["output_text_token"] == 500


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
    assert event.detail["usage"]["input_text_token"] == 100  # base fields preserved


async def test_record_chat_completion_splits_cached_at_discounted_rate(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_chat_completion(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.POST_CALL_ANALYSIS,
        model="aliceai-llm-flash",
        input_tokens=1_000,
        output_tokens=100,
        cached_tokens=800,
    )

    event = (await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))).scalar_one()
    assert event.detail["usage"]["input_text_token"] == 200  # 1000 inclusive − 800 cached
    assert event.detail["usage"]["cached_input_text_token"] == 800
    assert event.detail["usage"]["output_text_token"] == 100
    # 0,1 / 0,025 / 0,2 ₽ per 1k → 0,02 + 0,02 + 0,02 = 0,06 ₽, and ₽ prices never take the FX leg.
    assert event.amount_minor == round(((200 * 100 + 800 * 25 + 100 * 200) / 1_000_000) * 100) == 6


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
    "category,has_call",
    [
        (CostCategoryEnum.TELEPHONY_VOICE, True),
        (CostCategoryEnum.TELEPHONY_SMS, True),
        (CostCategoryEnum.FRAUD_DETECTION, False),
    ],
)
async def test_record_external_usd_converts_to_rub(category, has_call, create_call, test_user, db_session):
    call = await create_call() if has_call else None
    await db_session.commit()

    amount_usd = 0.123
    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        category=category,
        source="test-provider",
        amount_usd=amount_usd,
        call_id=call.id if has_call else None,
        detail={"trace": "x"},
    )

    result = await db_session.execute(
        select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id, CostEvent.category == category)
    )
    event = result.scalar_one()
    assert event.amount_minor == round(amount_usd * USD_TO_RUB * 100)
    assert event.source == "test-provider"
    assert event.detail["trace"] == "x"
    assert event.detail["provider_cost_usd"] == pytest.approx(amount_usd)
    # Workspace-scoped (no call) when has_call=False.
    assert (event.call_id is None) is (not has_call)


@pytest.mark.parametrize("amount", [0.0, -0.5])
async def test_record_external_usd_skips_non_positive(amount, create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        source="exolve",
        amount_usd=amount,
    )

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    assert result.scalar_one_or_none() is None


@pytest.mark.parametrize("amount", [0.0, -0.01])
async def test_record_external_usd_workspace_scope_skips_non_positive(amount, test_user, db_session):
    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        category=CostCategoryEnum.FRAUD_DETECTION,
        source="openai",
        amount_usd=amount,
    )

    result = await db_session.execute(select(CostEvent).where(CostEvent.workspace_id == test_user.workspace_id))
    assert result.scalar_one_or_none() is None


async def test_vendor_spend_by_category_groups_by_category(create_call, test_user, db_session):
    call_a = await create_call()
    call_b = await create_call()
    await db_session.commit()

    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        call_id=call_a.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        source="exolve",
        amount_usd=0.10,
    )
    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        call_id=call_b.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        source="exolve",
        amount_usd=0.20,
    )
    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        category=CostCategoryEnum.FRAUD_DETECTION,
        source="openai",
        amount_usd=0.05,
    )

    agg = await CostService.vendor_spend_by_category(test_user.workspace_id)

    # round(0.10 + 0.20, ...) suffers float noise; sum the per-row rounded values instead.
    expected_voice = round(0.10 * USD_TO_RUB * 100) + round(0.20 * USD_TO_RUB * 100)
    assert agg[CostCategoryEnum.TELEPHONY_VOICE.value] == expected_voice
    assert agg[CostCategoryEnum.FRAUD_DETECTION.value] == round(0.05 * USD_TO_RUB * 100)


async def test_record_external_usd_dedups_voice_on_unique_violation(create_call, test_user, db_session, caplog):
    call = await create_call()
    await db_session.commit()

    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        source="exolve",
        amount_usd=0.10,
        detail={"call_sid": "CA1"},
    )
    with caplog.at_level("INFO", logger="src.services.cost_tracking"):
        # MUST NOT RAISE — IntegrityError is caught.
        await CostService.record_external_usd(
            workspace_id=test_user.workspace_id,
            call_id=call.id,
            category=CostCategoryEnum.TELEPHONY_VOICE,
            source="exolve",
            amount_usd=0.10,
            detail={"call_sid": "CA1"},
        )

    assert any("Skipping duplicate telephony_voice" in r.message for r in caplog.records)


async def test_record_external_usd_dedups_sms_per_message_sid(create_call, test_user, db_session, caplog):
    # SMS unique key includes detail->>'message_sid' — duplicate sid on same call must be silently
    # rejected and logged at INFO.
    call = await create_call()
    await db_session.commit()

    await CostService.record_external_usd(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.TELEPHONY_SMS,
        source="exolve",
        amount_usd=0.01,
        detail={"message_sid": "SM_a"},
    )
    with caplog.at_level("INFO", logger="src.services.cost_tracking"):
        # Duplicate of SM_a — should be silently dedup'd, no raise.
        await CostService.record_external_usd(
            workspace_id=test_user.workspace_id,
            call_id=call.id,
            category=CostCategoryEnum.TELEPHONY_SMS,
            source="exolve",
            amount_usd=0.01,
            detail={"message_sid": "SM_a"},
        )

    assert any("Skipping duplicate telephony_sms" in r.message and "SM_a" in r.message for r in caplog.records)


async def test_vendor_spend_by_category_respects_period_bounds(create_call, test_user, db_session):
    # (call_id, category) is unique-per-call for telephony — use two calls so both rows persist.
    call_old = await create_call()
    call_recent = await create_call()

    now = utcnow()
    old_event = CostEvent(
        workspace_id=test_user.workspace_id,
        call_id=call_old.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        amount_minor=10_000,
        currency=CurrencyEnum.RUB,
        source="exolve",
        created_at=now - timedelta(days=30),
    )
    recent_event = CostEvent(
        workspace_id=test_user.workspace_id,
        call_id=call_recent.id,
        category=CostCategoryEnum.TELEPHONY_VOICE,
        amount_minor=5_000,
        currency=CurrencyEnum.RUB,
        source="exolve",
        created_at=now - timedelta(hours=1),
    )
    db_session.add_all([old_event, recent_event])
    await db_session.commit()

    # No bounds → both rows.
    full = await CostService.vendor_spend_by_category(test_user.workspace_id)
    assert full[CostCategoryEnum.TELEPHONY_VOICE.value] == 15_000

    # Period that includes only the recent row.
    scoped = await CostService.vendor_spend_by_category(
        test_user.workspace_id,
        period_start=now - timedelta(days=1),
        period_end=now + timedelta(minutes=1),
    )
    assert scoped[CostCategoryEnum.TELEPHONY_VOICE.value] == 5_000


async def test_vendor_spend_by_category_empty_returns_empty_dict(test_user):
    agg = await CostService.vendor_spend_by_category(uuid4())
    assert agg == {}


async def test_a_dead_fx_rate_still_records_rub_priced_usage(create_call, test_user, db_session, monkeypatch):
    call = await create_call()
    await db_session.commit()

    async def dead_rate() -> float:
        raise RuntimeError("FX rate unavailable: no stored rate and all sources failed")

    monkeypatch.setattr("src.services.cost_tracking.get_usd_to_rub", dead_rate)
    units = {Unit.INPUT_AUDIO_SECOND: 60.0}
    expected_rub = price_usage(_YANDEX_REALTIME, units)

    await CostService.record_cost(
        test_user.workspace_id,
        call.id,
        CostCategoryEnum.REALTIME_TOKENS,
        _YANDEX_REALTIME,
        units,
    )

    event = (
        await db_session.execute(
            select(CostEvent).where(
                CostEvent.call_id == call.id,
                CostEvent.category == CostCategoryEnum.REALTIME_TOKENS,
            )
        )
    ).scalar_one()
    assert event.amount_minor == round(expected_rub * 100)
    assert "usd_to_rub" not in event.detail
    assert event.detail["usage"]["input_audio_second"] == 60.0


async def test_a_dead_fx_rate_still_skips_usd_priced_usage(create_call, test_user, db_session, monkeypatch):
    call = await create_call()
    await db_session.commit()

    async def dead_rate() -> float:
        raise RuntimeError("FX rate unavailable: no stored rate and all sources failed")

    monkeypatch.setattr("src.services.cost_tracking.get_usd_to_rub", dead_rate)

    await CostService.record_cost(
        test_user.workspace_id,
        call.id,
        CostCategoryEnum.REALTIME_TOKENS,
        _REALTIME_MODEL,
        {Unit.INPUT_TEXT_TOKEN: 100},
    )

    rows = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.call_id == call.id, CostEvent.category == CostCategoryEnum.REALTIME_TOKENS
                )
            )
        )
        .scalars()
        .all()
    )
    assert rows == []


async def test_synthesis_is_priced_per_started_250_character_request(create_call, test_user, db_session):
    call = await create_call()

    await CostService.record_cost(
        test_user.workspace_id,
        call.id,
        CostCategoryEnum.SPEECH_SYNTHESIS,
        SYNTHESIS_MODEL,
        {Unit.SYNTHESIS_REQUEST: synthesis_requests("x" * 251)},
    )

    event = (
        await db_session.execute(select(CostEvent).where(CostEvent.category == CostCategoryEnum.SPEECH_SYNTHESIS.value))
    ).scalar_one()
    assert event.amount_minor == round(0.1626 * 2 * 100)
    assert event.source == SYNTHESIS_MODEL
    assert event.call_id == call.id


async def test_vendor_spend_excludes_the_customer_charge(create_call, test_user, db_session):
    call = await create_call()
    db_session.add_all(
        [
            CostEvent(
                workspace_id=test_user.workspace_id,
                call_id=call.id,
                category=CostCategoryEnum.SPEECH_SYNTHESIS.value,
                amount_minor=1_000,
                currency=CurrencyEnum.RUB,
            ),
            CostEvent(
                workspace_id=test_user.workspace_id,
                call_id=call.id,
                category=CostCategoryEnum.CUSTOMER_CALL_CHARGE.value,
                amount_minor=9_999,
                currency=CurrencyEnum.RUB,
            ),
        ]
    )
    await db_session.commit()

    spend = await CostService.vendor_spend_by_category(test_user.workspace_id)

    assert spend == {CostCategoryEnum.SPEECH_SYNTHESIS.value: 1_000}


async def test_the_same_telephony_cost_is_recorded_once_under_cron_overlap(create_call, test_user, db_session):
    call = await create_call()
    detail = {"call_sid": "CA-duplicate-under-overlap"}

    first = await CostService.record_external_usd(
        test_user.workspace_id,
        CostCategoryEnum.TELEPHONY_VOICE,
        "exolve",
        0.05,
        call_id=call.id,
        detail=detail,
    )
    second = await CostService.record_external_usd(
        test_user.workspace_id,
        CostCategoryEnum.TELEPHONY_VOICE,
        "exolve",
        0.05,
        call_id=call.id,
        detail=detail,
    )

    assert first is True
    assert second is False

    rows = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.call_id == call.id,
                    CostEvent.category == CostCategoryEnum.TELEPHONY_VOICE.value,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
