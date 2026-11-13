import pytest
from sqlalchemy import select

from src.ai.models import SYNTHESIS_MODEL, TEXT_MODEL, Unit, price_usage, synthesis_requests
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.common import CurrencyEnum
from src.models.cost_event import CostEvent
from src.models.workspace import Workspace
from src.services.cost_tracking import CostService
from tests.conftest import TEST_USD_TO_RUB

USD_CHAT_MODEL = "gpt-6-sol"
YANDEX_REALTIME = "speech-realtime-260528"


async def test_record_cost_usd_chat_tokens(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    units = {
        Unit.INPUT_TEXT_TOKEN: 1_000,
        Unit.CACHED_INPUT_TEXT_TOKEN: 2_000,
        Unit.OUTPUT_TEXT_TOKEN: 500,
    }
    expected_usd = (1_000 * 2.0 + 2_000 * 0.20 + 500 * 10.0) / 1_000_000
    await CostService.record_cost(test_user.workspace_id, call.id, CostCategoryEnum.PLAYGROUND, USD_CHAT_MODEL, units)

    result = await db_session.execute(
        select(CostEvent).where(
            CostEvent.call_id == call.id,
            CostEvent.category == CostCategoryEnum.PLAYGROUND,
        )
    )
    event = result.scalar_one()
    assert event.amount_minor == round(expected_usd * TEST_USD_TO_RUB * 100)
    assert event.currency == CurrencyEnum.RUB
    assert event.source == USD_CHAT_MODEL
    assert event.detail["usage"] == {unit.value: quantity for unit, quantity in units.items()}
    assert event.detail["provider_currency"] == CurrencyEnum.USD.value
    assert event.detail["provider_amount"] == pytest.approx(expected_usd)
    assert event.detail["provider_cost_usd"] == pytest.approx(expected_usd)
    assert event.detail["usd_to_rub"] == TEST_USD_TO_RUB


async def test_record_cost_yandex_realtime_additive(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    units = {Unit.OUTPUT_TEXT_TOKEN: 1_000, Unit.INPUT_AUDIO_SECOND: 10.0, Unit.OUTPUT_AUDIO_SECOND: 4.0}
    expected_rub = 1_000 * 200 / 1_000_000 + 10.0 * 0.0264 + 4.0 * 0.0203
    await CostService.record_cost(
        test_user.workspace_id,
        call.id,
        CostCategoryEnum.REALTIME_TOKENS,
        YANDEX_REALTIME,
        units,
    )

    result = await db_session.execute(
        select(CostEvent).where(
            CostEvent.call_id == call.id,
            CostEvent.category == CostCategoryEnum.REALTIME_TOKENS,
        )
    )
    event = result.scalar_one()
    assert event.amount_minor == round(expected_rub * 100)
    assert event.currency is CurrencyEnum.RUB
    assert event.source == YANDEX_REALTIME
    assert event.detail["provider_currency"] == CurrencyEnum.RUB.value
    assert event.detail["provider_amount"] == pytest.approx(expected_rub)
    assert event.detail["usage"]["input_audio_second"] == 10.0
    assert event.detail["usage"]["output_audio_second"] == 4.0
    assert event.detail["usage"]["output_text_token"] == 1_000
    assert expected_rub > price_usage(YANDEX_REALTIME, {Unit.INPUT_AUDIO_SECOND: 10.0})


@pytest.mark.parametrize(
    "model,units,expected_log",
    [
        (TEXT_MODEL, {Unit.INPUT_TEXT_TOKEN: 0, Unit.OUTPUT_TEXT_TOKEN: 0}, None),
        (TEXT_MODEL, {Unit.INPUT_AUDIO_SECOND: 30.0}, "Zero cost"),
        ("model-does-not-exist", {Unit.OUTPUT_TEXT_TOKEN: 100}, "Failed to record"),
    ],
)
async def test_record_cost_writes_no_event(model, units, expected_log, create_call, test_user, db_session, caplog):
    call = await create_call()
    await db_session.commit()

    with caplog.at_level("WARNING"):
        await CostService.record_cost(test_user.workspace_id, call.id, CostCategoryEnum.PLAYGROUND, model, units)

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
        model=TEXT_MODEL,
        input_tokens=1_000,
        output_tokens=500,
    )

    expected_rub = price_usage(TEXT_MODEL, {Unit.INPUT_TEXT_TOKEN: 1_000, Unit.OUTPUT_TEXT_TOKEN: 500})
    result = await db_session.execute(
        select(CostEvent).where(CostEvent.call_id == call.id, CostEvent.category == category)
    )
    event = result.scalar_one()
    assert event.amount_minor == round(expected_rub * 100)
    assert event.source == TEXT_MODEL
    assert event.detail["usage"]["input_text_token"] == 1_000
    assert event.detail["usage"]["output_text_token"] == 500


async def test_record_chat_completion_merges_extra_detail(create_call, test_user, db_session):
    call = await create_call()
    await db_session.commit()

    await CostService.record_chat_completion(
        workspace_id=test_user.workspace_id,
        call_id=call.id,
        category=CostCategoryEnum.SELF_LEARNING,
        model=TEXT_MODEL,
        input_tokens=100,
        output_tokens=50,
        extra_detail={"reflection_kind": "guideline", "iteration": 2},
    )

    result = await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))
    event = result.scalar_one()
    assert event.detail["reflection_kind"] == "guideline"
    assert event.detail["iteration"] == 2
    assert event.detail["usage"]["input_text_token"] == 100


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
    assert event.detail["usage"]["input_text_token"] == 200
    assert event.detail["usage"]["cached_input_text_token"] == 800
    assert event.detail["usage"]["output_text_token"] == 100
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


async def test_a_dead_fx_rate_still_records_rub_priced_usage(create_call, test_user, db_session, monkeypatch):
    call = await create_call()
    await db_session.commit()

    async def dead_rate() -> float:
        raise RuntimeError("FX rate unavailable: no stored rate and all sources failed")

    monkeypatch.setattr("src.services.cost_tracking.get_usd_to_rub", dead_rate)
    units = {Unit.INPUT_AUDIO_SECOND: 60.0}
    expected_rub = price_usage(YANDEX_REALTIME, units)

    await CostService.record_cost(
        test_user.workspace_id,
        call.id,
        CostCategoryEnum.REALTIME_TOKENS,
        YANDEX_REALTIME,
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


async def test_a_dead_fx_rate_preserves_native_usd_usage(create_call, test_user, db_session, monkeypatch):
    call = await create_call()
    await db_session.commit()

    async def dead_rate() -> float:
        raise RuntimeError("FX rate unavailable: no stored rate and all sources failed")

    monkeypatch.setattr("src.services.cost_tracking.get_usd_to_rub", dead_rate)

    await CostService.record_cost(
        test_user.workspace_id,
        call.id,
        CostCategoryEnum.PLAYGROUND,
        USD_CHAT_MODEL,
        {Unit.INPUT_TEXT_TOKEN: 10_000, Unit.OUTPUT_TEXT_TOKEN: 5_000},
    )

    rows = (
        (
            await db_session.execute(
                select(CostEvent).where(
                    CostEvent.call_id == call.id,
                    CostEvent.category == CostCategoryEnum.PLAYGROUND,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].currency is CurrencyEnum.USD
    assert rows[0].amount_minor == 7
    assert rows[0].source == USD_CHAT_MODEL
    assert rows[0].detail["provider_currency"] == CurrencyEnum.USD.value
    assert rows[0].detail["provider_amount"] == pytest.approx(0.07)
    assert "usd_to_rub" not in rows[0].detail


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
    assert event.amount_minor == 50
    assert event.source == SYNTHESIS_MODEL
    assert event.call_id == call.id


@pytest.mark.parametrize("currency", [CurrencyEnum.BYN, CurrencyEnum.KZT])
async def test_shared_rub_provider_cost_never_becomes_local_currency(currency, create_call, db_session, monkeypatch):
    monkeypatch.setattr(CONFIG, "DEFAULT_CURRENCY", currency)
    call = await create_call()
    units = {Unit.INPUT_AUDIO_SECOND: 60}
    await CostService.record_cost(call.workspace_id, call.id, CostCategoryEnum.REALTIME_TOKENS, YANDEX_REALTIME, units)
    event = (await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))).scalar_one()
    assert event.currency is CurrencyEnum.RUB
    assert event.amount_minor == round(price_usage(YANDEX_REALTIME, units) * 100)
    assert event.detail["provider_currency"] == CurrencyEnum.RUB.value
    assert event.detail["estimated"] is True


async def test_unknown_estimate_is_not_a_reconciled_zero(create_call, db_session):
    call = await create_call()
    await CostService.record_estimate(
        call.workspace_id,
        call.id,
        CostCategoryEnum.TELEPHONY_VOICE,
        "exolve",
        None,
        CurrencyEnum.RUB,
        {"call_sid": "unknown-inbound"},
    )
    event = (await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))).scalar_one()
    assert event.amount_minor == 0
    assert event.detail["provider_amount"] is None
    assert event.detail["cost_known"] is False
    assert event.detail["reconciled_zero"] is False


async def test_estimates_preserve_native_currency_and_known_zero(create_call, db_session):
    for currency in CurrencyEnum:
        for amount in (0, 1.76):
            call = await create_call()
            assert await CostService.record_estimate(
                call.workspace_id, call.id, CostCategoryEnum.TELEPHONY_VOICE, "carrier", amount, currency, {}
            )
            event = (await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))).scalar_one()
            assert event.currency is currency
            assert event.amount_minor == round(amount * 100)
            assert event.detail["provider_amount"] == amount
            assert event.detail["provider_currency"] == currency.value
            assert event.detail["estimated"] is True
            assert event.detail["cost_known"] is True
            assert event.detail["reconciled_zero"] is (amount == 0)


async def test_estimate_replay_preserves_one_cost_and_unrelated_work(create_call, db_session):
    for category in (
        CostCategoryEnum.TELEPHONY_VOICE,
        CostCategoryEnum.TELEPHONY_TRANSFER,
        CostCategoryEnum.TELEPHONY_MARKING,
    ):
        call = await create_call(call_sid=f"LK_{category.value}")
        detail = {"call_sid": call.call_sid}
        assert await CostService.record_estimate(
            call.workspace_id, call.id, category, "exolve", 0.30, CurrencyEnum.RUB, detail
        )
        workspace = await db_session.get(Workspace, call.workspace_id)
        workspace.name = category.value
        await db_session.flush()

        assert not await CostService.record_estimate(
            call.workspace_id, call.id, category, "exolve", 0.30, CurrencyEnum.RUB, detail
        )

        await db_session.refresh(workspace)
        assert workspace.name == category.value
        event = (await db_session.execute(select(CostEvent).where(CostEvent.call_id == call.id))).scalar_one()
        assert event.category == category.value
        assert event.amount_minor == 30


async def test_failed_estimate_write_surfaces_for_retry(create_call, monkeypatch):
    call = await create_call()

    def failed_db():
        raise OSError("temporary database outage")

    monkeypatch.setattr("src.services.cost_tracking.db_context", failed_db)
    with pytest.raises(OSError):
        await CostService.record_estimate(
            call.workspace_id,
            call.id,
            CostCategoryEnum.TELEPHONY_TRANSFER,
            "exolve",
            1.76,
            CurrencyEnum.RUB,
            {},
        )
