import pytest

from src.ai.models import MODEL_REGISTRY, compute_chat_cost, get_realtime_pricing, resolve_voice


def test_registry_spec_id_matches_dict_key():
    for key, spec in MODEL_REGISTRY.items():
        assert key == spec.id, f"Dict key '{key}' != spec.id '{spec.id}'"


def test_registry_all_models_have_positive_rpm():
    for model_id, spec in MODEL_REGISTRY.items():
        assert spec.rpm > 0, f"{model_id} has rpm={spec.rpm}"


def test_registry_realtime_models_have_valid_pricing():
    realtime = {mid: s for mid, s in MODEL_REGISTRY.items() if s.pricing is not None}
    assert len(realtime) >= 1, "No realtime models found"

    for mid, spec in realtime.items():
        p = spec.pricing
        assert p.INPUT_TEXT_PER_M > 0, f"{mid} INPUT_TEXT_PER_M"
        assert p.OUTPUT_TEXT_PER_M > 0, f"{mid} OUTPUT_TEXT_PER_M"
        assert p.INPUT_AUDIO_PER_M > 0, f"{mid} INPUT_AUDIO_PER_M"
        assert p.OUTPUT_AUDIO_PER_M > 0, f"{mid} OUTPUT_AUDIO_PER_M"
        # Cached rate must not exceed full rate.
        assert p.CACHED_INPUT_TEXT_PER_M <= p.INPUT_TEXT_PER_M, f"{mid} cached text > full"
        assert p.CACHED_INPUT_AUDIO_PER_M <= p.INPUT_AUDIO_PER_M, f"{mid} cached audio > full"


def test_registry_chat_models_have_positive_input_price():
    chat = {mid: s for mid, s in MODEL_REGISTRY.items() if s.pricing is None and s.output_per_m > 0}
    assert len(chat) >= 1, "No chat models found"

    for mid, spec in chat.items():
        assert spec.input_per_m > 0, f"{mid} has zero input_per_m"


def test_compute_chat_cost_gpt5_4():
    # gpt-5.4: input_per_m=2.50, output_per_m=15.0
    cost = compute_chat_cost("gpt-5.4", 500, 100)
    expected = (500 * 2.50 + 100 * 15.0) / 1_000_000
    assert cost == pytest.approx(expected)
    assert cost == pytest.approx(0.002750)


def test_compute_chat_cost_embedding():
    # text-embedding-3-small: input_per_m=0.02, output_per_m=0.0
    cost = compute_chat_cost("text-embedding-3-small", 1_000_000, 0)
    assert cost == pytest.approx(0.02)


def test_compute_chat_cost_zero_tokens():
    assert compute_chat_cost("gpt-5.4", 0, 0) == 0.0


def test_compute_chat_cost_unknown_model_raises():
    with pytest.raises(KeyError, match="nonexistent-model"):
        compute_chat_cost("nonexistent-model", 100, 50)


def test_realtime_pricing_valid_model():
    p = get_realtime_pricing("gpt-realtime-1.5")
    assert p.INPUT_TEXT_PER_M == 4.0
    assert p.OUTPUT_AUDIO_PER_M == 64.0


def test_realtime_pricing_chat_model_raises():
    with pytest.raises(KeyError, match="no realtime pricing"):
        get_realtime_pricing("gpt-4o")


def test_realtime_pricing_unknown_model_raises():
    with pytest.raises(KeyError, match="nonexistent"):
        get_realtime_pricing("nonexistent")


def test_registry_realtime_models_with_voices():
    realtime_with_voices = {mid: s for mid, s in MODEL_REGISTRY.items() if s.pricing is not None and s.voices}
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
