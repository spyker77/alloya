import pytest

from src.ai.models import MODEL_REGISTRY, Unit, price_usage, resolve_voice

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
        assert spec.input_per_m > 0, f"{mid} has zero input_per_m"


def test_input_output_per_m_props_derive_from_rates():
    spec = MODEL_REGISTRY["gpt-5.4"]
    assert spec.input_per_m == pytest.approx(2.50)
    assert spec.output_per_m == pytest.approx(15.0)


def test_price_usage_sums_line_items():
    cost = price_usage("gpt-5.4", {Unit.INPUT_TEXT_TOKEN: 500, Unit.OUTPUT_TEXT_TOKEN: 100})
    assert cost == pytest.approx((500 * 2.50 + 100 * 15.0) / _PER_M)


def test_price_usage_ignores_units_a_model_does_not_bill():
    # gpt-5.4 has no audio rates → audio units cost nothing (no crash, no charge).
    cost = price_usage("gpt-5.4", {Unit.INPUT_TEXT_TOKEN: 500, Unit.OUTPUT_AUDIO_SECOND: 999})
    assert cost == pytest.approx(500 * 2.50 / _PER_M)


def test_price_usage_empty_units_is_zero():
    assert price_usage("gpt-5.4", {}) == 0.0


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

    text = (1_000 * 0.819672 + 500 * 1.639344) / _PER_M
    audio = 60.0 * 0.0002163934 + 20.0 * 0.0001663934
    assert total == pytest.approx(text + audio)
    assert text > 0  # the previously-dropped component


@pytest.mark.parametrize(
    "model,unbilled_unit",
    [
        ("speech-realtime-260528", Unit.OUTPUT_AUDIO_TOKEN),  # Yandex bills audio per second, not per token
        ("gpt-realtime-1.5", Unit.OUTPUT_AUDIO_SECOND),  # OpenAI bills audio per token, not per second
    ],
)
def test_realtime_model_ignores_unbilled_audio_unit(model, unbilled_unit):
    # A model charges nothing for an audio unit it doesn't bill, so emitting every fact
    # is safe (no double count).
    base = {Unit.OUTPUT_TEXT_TOKEN: 100}
    assert price_usage(model, {**base, unbilled_unit: 5_000}) == pytest.approx(price_usage(model, base))


def test_registry_realtime_models_with_voices():
    realtime_with_voices = {mid: s for mid, s in MODEL_REGISTRY.items() if s.voices}
    assert len(realtime_with_voices) >= 2, "Expected at least OpenAI + Gemini"
    for mid, spec in realtime_with_voices.items():
        assert all(isinstance(v, str) for v in spec.voices), f"{mid} voices must be strings"


def test_resolve_voice_valid_openai():
    assert resolve_voice("gpt-realtime-1.5", "alloy") == "alloy"


def test_resolve_voice_valid_gemini():
    assert resolve_voice("gemini-3.1-flash-live-preview", "Aoede") == "Aoede"


def test_resolve_voice_invalid_falls_back_to_first():
    result = resolve_voice("gemini-3.1-flash-live-preview", "alloy")
    spec = MODEL_REGISTRY["gemini-3.1-flash-live-preview"]
    assert result == spec.voices[0]


def test_resolve_voice_unknown_model_returns_unchanged():
    assert resolve_voice("nonexistent-model", "whatever") == "whatever"
