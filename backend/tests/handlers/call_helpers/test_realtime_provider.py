from src.handlers.call_helpers.realtime_provider import CascadeProvider, get_voice_provider


def test_the_voice_runtime_selects_native_intake():
    provider = get_voice_provider()

    assert isinstance(provider, CascadeProvider)
