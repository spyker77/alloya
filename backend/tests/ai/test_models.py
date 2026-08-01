import pytest

from src.ai.models import DEFAULT_REALTIME_MODEL, MODEL_REGISTRY, Unit, price_usage
from src.enums.assistant import ModelProviderEnum, YandexVoiceEnum
from src.enums.common import CurrencyEnum

_PER_M = 1_000_000


def test_registry_spec_id_matches_dict_key():
    for key, spec in MODEL_REGISTRY.items():
        assert key == spec.id, f"Dict key '{key}' != spec.id '{spec.id}'"


def test_registry_all_models_have_positive_rpm():
    for model_id, spec in MODEL_REGISTRY.items():
        assert spec.rpm > 0, f"{model_id} has rpm={spec.rpm}"


def test_registry_every_model_has_rates():
    for model_id, spec in MODEL_REGISTRY.items():
        assert spec.rates, f"{model_id} has no rates"
        assert all(r >= 0 for r in spec.rates.values()), f"{model_id} has a negative rate"


def test_registry_realtime_models_price_text_and_audio():
    realtime = {mid: s for mid, s in MODEL_REGISTRY.items() if s.voices}
    assert len(realtime) >= 1, "No realtime models found"

    for mid, spec in realtime.items():
        assert spec.rates.get(Unit.INPUT_TEXT_TOKEN, 0) > 0, f"{mid} INPUT_TEXT_TOKEN"
        assert spec.rates.get(Unit.OUTPUT_TEXT_TOKEN, 0) > 0, f"{mid} OUTPUT_TEXT_TOKEN"
        prices_audio = spec.rates.get(Unit.OUTPUT_AUDIO_TOKEN, 0) > 0 or spec.rates.get(Unit.OUTPUT_AUDIO_SECOND, 0) > 0
        assert prices_audio, f"{mid} prices no audio"


def test_registry_chat_models_have_positive_input_price():
    chat = {mid: s for mid, s in MODEL_REGISTRY.items() if not s.voices}
    assert len(chat) >= 1, "No chat/embedding models found"
    for mid, spec in chat.items():
        assert spec.rates.get(Unit.INPUT_TEXT_TOKEN, 0) > 0, f"{mid} has zero input price"


def test_price_usage_sums_line_items():
    cost = price_usage("gpt-5.6-sol", {Unit.INPUT_TEXT_TOKEN: 500, Unit.OUTPUT_TEXT_TOKEN: 100})
    assert cost == pytest.approx((500 * 5.0 + 100 * 30.0) / _PER_M)


def test_price_usage_ignores_units_a_model_does_not_bill():
    # gpt-5.6-sol has no audio rates → audio units cost nothing (no crash, no charge).
    cost = price_usage("gpt-5.6-sol", {Unit.INPUT_TEXT_TOKEN: 500, Unit.OUTPUT_AUDIO_SECOND: 999})
    assert cost == pytest.approx(500 * 5.0 / _PER_M)


def test_price_usage_empty_units_is_zero():
    assert price_usage("gpt-5.6-sol", {}) == 0.0


def test_price_usage_unknown_model_raises():
    with pytest.raises(KeyError, match="nonexistent-model"):
        price_usage("nonexistent-model", {Unit.INPUT_TEXT_TOKEN: 1})


def test_yandex_realtime_bills_text_tokens_and_audio_seconds():
    # Regression: the bill is ADDITIVE (generated text tokens + audio per second). An
    # earlier model priced audio-seconds only and dropped the dominant token component.
    units = {
        Unit.INPUT_TEXT_TOKEN: 1_000,
        Unit.OUTPUT_TEXT_TOKEN: 500,
        Unit.INPUT_AUDIO_SECOND: 60.0,
        Unit.OUTPUT_AUDIO_SECOND: 20.0,
    }
    total = price_usage("speech-realtime-260528", units)

    text = (1_000 * 100 + 500 * 200) / _PER_M  # 0,1 ₽ and 0,2 ₽ per 1k tokens
    audio = 60.0 * 0.0264 + 20.0 * 0.0203  # ₽ per second
    assert total == pytest.approx(text + audio)
    assert text > 0  # the previously-dropped component


@pytest.mark.parametrize(
    "model,unbilled_unit",
    [
        ("speech-realtime-260528", Unit.OUTPUT_AUDIO_TOKEN),  # Yandex bills audio per second, not per token
        ("gpt-realtime-2.1", Unit.OUTPUT_AUDIO_SECOND),  # OpenAI bills audio per token, not per second
    ],
)
def test_realtime_model_ignores_unbilled_audio_unit(model, unbilled_unit):
    # A model charges nothing for an audio unit it doesn't bill, so emitting every fact
    # is safe (no double count).
    base = {Unit.OUTPUT_TEXT_TOKEN: 100}
    assert price_usage(model, {**base, unbilled_unit: 5_000}) == pytest.approx(price_usage(model, base))


def test_registry_realtime_models_with_voices():
    realtime_with_voices = {mid: s for mid, s in MODEL_REGISTRY.items() if s.voices}
    assert len(realtime_with_voices) >= 2, "Expected at least OpenAI + Yandex"
    for mid, spec in realtime_with_voices.items():
        assert all(isinstance(v, str) for v in spec.voices), f"{mid} voices must be strings"


def test_registry_search_capable_models_price_both_search_units():
    for model_id, spec in MODEL_REGISTRY.items():
        if Unit.TOOL_TEXT_TOKEN not in spec.rates:
            continue
        assert spec.rates[Unit.TOOL_TEXT_TOKEN] > 0, f"{model_id} meters tool tokens at zero"
        assert spec.rates.get(Unit.FILE_SEARCH_REQUEST, 0) > 0, f"{model_id} bills per search but prices it at 0"


def test_registry_yandex_rates_are_denominated_in_rubles():
    for model_id, spec in MODEL_REGISTRY.items():
        expected = CurrencyEnum.RUB if spec.provider is ModelProviderEnum.YANDEX else CurrencyEnum.USD
        assert spec.currency is expected, f"{model_id} priced in {spec.currency}, but billed by {spec.provider}"


def test_shipped_realtime_model_covers_every_storable_voice():
    spec = MODEL_REGISTRY[DEFAULT_REALTIME_MODEL]
    orphaned = set(YandexVoiceEnum) - set(spec.voices)

    assert not orphaned, f"{DEFAULT_REALTIME_MODEL} does not offer stored voices: {sorted(orphaned)}"


def test_every_billed_unit_a_model_can_emit_has_a_rate():
    realtime = {k: v for k, v in MODEL_REGISTRY.items() if Unit.INPUT_AUDIO_SECOND in v.rates}
    assert realtime, "no realtime models in the registry — this guard has silently stopped guarding"
    for name, spec in realtime.items():
        for unit in (Unit.INPUT_TEXT_TOKEN, Unit.OUTPUT_TEXT_TOKEN, Unit.OUTPUT_AUDIO_SECOND):
            assert spec.rates.get(unit), f"{name} bills {unit} at zero or not at all"
