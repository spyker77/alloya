import pytest

from src.ai.models import (
    MODEL_REGISTRY,
    SYNTHESIS_MODEL,
    TEXT_MODEL_ORDER,
    VOICE_ANSWER_MODEL,
    ModelKind,
    Unit,
    price_usage,
    synthesis_requests,
)
from src.enums.assistant import ModelProviderEnum, YandexVoiceEnum
from src.enums.common import CurrencyEnum

PER_M = 1_000_000


def test_registry_spec_id_matches_dict_key():
    for key, spec in MODEL_REGISTRY.items():
        assert key == spec.id


def test_registry_all_models_have_positive_rpm():
    for spec in MODEL_REGISTRY.values():
        assert spec.rpm > 0


def test_registry_every_model_has_rates():
    for spec in MODEL_REGISTRY.values():
        assert spec.rates
        assert all(r >= 0 for r in spec.rates.values())


def test_registry_realtime_models_price_text_and_audio():
    realtime = {mid: s for mid, s in MODEL_REGISTRY.items() if s.voices}
    assert len(realtime) >= 1

    for spec in realtime.values():
        assert spec.rates.get(Unit.INPUT_TEXT_TOKEN, 0) > 0
        assert spec.rates.get(Unit.OUTPUT_TEXT_TOKEN, 0) > 0
        prices_audio = spec.rates.get(Unit.OUTPUT_AUDIO_TOKEN, 0) > 0 or spec.rates.get(Unit.OUTPUT_AUDIO_SECOND, 0) > 0
        assert prices_audio


def test_registry_chat_models_have_positive_input_price():
    chat = {mid: s for mid, s in MODEL_REGISTRY.items() if s.kind is ModelKind.CHAT}
    assert len(chat) >= 1
    for spec in chat.values():
        assert spec.rates.get(Unit.INPUT_TEXT_TOKEN, 0) > 0


def test_price_usage_sums_line_items():
    cost = price_usage("deepseek-v4.1-flash-1017", {Unit.INPUT_TEXT_TOKEN: 500, Unit.OUTPUT_TEXT_TOKEN: 100})
    assert cost == pytest.approx((500 * 243.2 + 100 * 486.4) / PER_M)


def test_price_usage_ignores_units_a_model_does_not_bill():
    cost = price_usage("deepseek-v4.1-flash-1017", {Unit.INPUT_TEXT_TOKEN: 500, Unit.OUTPUT_AUDIO_SECOND: 999})
    assert cost == pytest.approx(500 * 243.2 / PER_M)


def test_price_usage_empty_units_is_zero():
    assert price_usage(VOICE_ANSWER_MODEL, {}) == 0.0


@pytest.mark.parametrize("model", ["nonexistent-model", "gpt-realtime-2.1"])
def test_price_usage_unknown_model_raises(model):
    with pytest.raises(KeyError, match=model):
        price_usage(model, {Unit.INPUT_TEXT_TOKEN: 1})


def test_yandex_realtime_bills_text_tokens_and_audio_seconds():
    units = {
        Unit.INPUT_TEXT_TOKEN: 1_000,
        Unit.OUTPUT_TEXT_TOKEN: 500,
        Unit.INPUT_AUDIO_SECOND: 60.0,
        Unit.OUTPUT_AUDIO_SECOND: 20.0,
    }
    total = price_usage("speech-realtime-260528", units)

    text = (1_000 * 100 + 500 * 200) / PER_M
    audio = 60.0 * 0.0264 + 20.0 * 0.0203
    assert total == pytest.approx(text + audio)
    assert text > 0


@pytest.mark.parametrize(
    "model,unbilled_unit",
    [
        ("speech-realtime-260528", Unit.OUTPUT_AUDIO_TOKEN),
        ("speech-realtime-max-tts-live", Unit.OUTPUT_AUDIO_TOKEN),
    ],
    ids=["yandex-bills-audio-per-second", "yandex-max-bills-audio-per-second"],
)
def test_realtime_model_ignores_unbilled_audio_unit(model, unbilled_unit):
    base = {Unit.OUTPUT_TEXT_TOKEN: 100}
    assert price_usage(model, {**base, unbilled_unit: 5_000}) == pytest.approx(price_usage(model, base))


def test_registry_realtime_models_with_voices():
    realtime_with_voices = {mid: s for mid, s in MODEL_REGISTRY.items() if s.voices}
    assert realtime_with_voices
    for spec in realtime_with_voices.values():
        assert all(isinstance(v, str) for v in spec.voices)


def test_registry_search_capable_models_price_both_search_units():
    for spec in MODEL_REGISTRY.values():
        if Unit.TOOL_TEXT_TOKEN not in spec.rates:
            continue
        assert spec.rates[Unit.TOOL_TEXT_TOKEN] > 0
        assert spec.rates.get(Unit.FILE_SEARCH_REQUEST, 0) > 0


def test_registry_ru_provider_rates_are_denominated_in_rubles():
    for spec in MODEL_REGISTRY.values():
        expected = (
            CurrencyEnum.RUB
            if spec.provider in (ModelProviderEnum.YANDEX, ModelProviderEnum.SELECTEL)
            else CurrencyEnum.USD
        )
        assert spec.currency is expected


def test_voice_uses_the_primary_of_two_independently_priced_deepseek_models():
    assert TEXT_MODEL_ORDER[0] == VOICE_ANSWER_MODEL
    assert set(TEXT_MODEL_ORDER) == {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1017"}
    assert all(MODEL_REGISTRY[model].kind is ModelKind.CHAT for model in TEXT_MODEL_ORDER)
    assert price_usage(
        "deepseek-v4.1-flash-1017",
        {Unit.INPUT_TEXT_TOKEN: 1000, Unit.CACHED_INPUT_TEXT_TOKEN: 1000, Unit.OUTPUT_TEXT_TOKEN: 1000},
    ) == pytest.approx(0.2432 + 0.0587 + 0.4864)


def test_the_default_call_stack_has_only_livetts_voices():
    assert {voice.value for voice in YandexVoiceEnum} == {"sofia", "vera", "vasily", "sergey", "denis", "irina"}


def test_historical_yandex_models_retain_their_voice_catalogs():
    assert MODEL_REGISTRY["speech-realtime-260528"].voices == ()
    assert MODEL_REGISTRY["speech-realtime-max-tts-live"].voices == tuple(YandexVoiceEnum)


def test_historical_realtime_and_current_livetts_costs_retain_their_tariffs():
    assert price_usage(
        "speech-realtime-max-tts-live",
        {
            Unit.INPUT_TEXT_TOKEN: 1000,
            Unit.CACHED_INPUT_TEXT_TOKEN: 1000,
            Unit.TOOL_TEXT_TOKEN: 1000,
            Unit.OUTPUT_TEXT_TOKEN: 1000,
            Unit.INPUT_AUDIO_SECOND: 60,
            Unit.OUTPUT_AUDIO_SECOND: 20,
        },
    ) == pytest.approx(0.3 + 0.075 + 0.075 + 0.5 + 60 * 0.0264 + 20 * 0.05)
    assert price_usage(SYNTHESIS_MODEL, {Unit.SYNTHESIS_REQUEST: synthesis_requests("а" * 251)}) == 0.5


def test_the_yandex_deepseek_v4_1_flash_tariff_remains_available():
    assert price_usage(
        "deepseek-v4.1-flash",
        {
            Unit.INPUT_TEXT_TOKEN: 1000,
            Unit.CACHED_INPUT_TEXT_TOKEN: 1000,
            Unit.TOOL_TEXT_TOKEN: 1000,
            Unit.OUTPUT_TEXT_TOKEN: 1000,
            Unit.FILE_SEARCH_REQUEST: 1,
        },
    ) == pytest.approx(0.3 + 0.075 + 0.075 + 0.5 + 0.3)


def test_every_billed_unit_a_model_can_emit_has_a_rate():
    realtime = {k: v for k, v in MODEL_REGISTRY.items() if v.kind is ModelKind.REALTIME}
    assert realtime
    for spec in realtime.values():
        for unit in (Unit.INPUT_TEXT_TOKEN, Unit.OUTPUT_TEXT_TOKEN):
            assert spec.rates.get(unit)
        assert spec.rates.get(Unit.INPUT_AUDIO_SECOND) or spec.rates.get(Unit.INPUT_AUDIO_TOKEN)
        assert spec.rates.get(Unit.OUTPUT_AUDIO_SECOND) or spec.rates.get(Unit.OUTPUT_AUDIO_TOKEN)


def test_a_transcription_model_bills_the_audio_it_listened_to():
    listeners = {k: v for k, v in MODEL_REGISTRY.items() if v.kind is ModelKind.TRANSCRIPTION}
    assert listeners
    for spec in listeners.values():
        assert spec.rates.get(Unit.INPUT_AUDIO_SECOND)
        assert not spec.voices
