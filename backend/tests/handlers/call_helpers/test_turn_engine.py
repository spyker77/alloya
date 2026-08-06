import base64

from src.handlers.call_helpers.session import BROWSER_BYTES_PER_MS
from src.handlers.call_helpers.turn_engine import ForwardAudio, TruncateResponse, TurnEngine

_TOOLS = frozenset({"end_call", "transfer_to_assistant"})
_CHUNK = base64.b64encode(b"\x00\x01" * 240).decode()  # 480 B decoded


def _engine(clock_value=None):
    clock = {"t": 100.0} if clock_value is None else {"t": clock_value}
    eng = TurnEngine(clock=lambda: clock["t"])
    eng._clock_box = clock  # test handle to advance the clock
    return eng


def _advance(eng, seconds):
    eng._clock_box["t"] += seconds


def test_clean_audio_is_forwarded():
    eng = _engine()
    assert eng.on_audio_delta("A", _CHUNK) == [ForwardAudio(_CHUNK)]


def test_leaked_turn_gates_audio():
    eng = _engine()
    # Text that resolves to a tool-call leak flips the guard; audio for that turn must be dropped.
    for part in ["Соединяю", '{"name":', ' "end_call"}']:
        eng.on_text_delta(part, _TOOLS)
    assert eng.leak_guard.suppress_audio is True
    assert eng.on_audio_delta("A", _CHUNK) == []


def test_caller_speaking_gates_audio_then_new_response_recovers():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)  # anchor response A
    eng.on_speech_started()
    assert eng.caller_speaking is True
    assert eng.on_audio_delta("A", _CHUNK) == []  # A is now the discarded item → dropped

    # A genuinely new response B resumes audio AND clears a stuck caller_speaking (missing speech_stopped).
    assert eng.on_audio_delta("B", _CHUNK) == [ForwardAudio(_CHUNK)]
    assert eng.caller_speaking is False


def test_barge_in_truncates_at_played_time_and_drops_tail():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)  # response A starts at t=100.0
    _advance(eng, 0.5)  # 500 ms heard

    intents = eng.on_speech_started()
    assert intents == [TruncateResponse("A", 500)]  # truncate at what was heard, not what was queued
    assert eng.discarded_item_id == "A"

    # A keeps streaming past the truncate (Yandex) → stays dropped.
    assert eng.on_audio_delta("A", _CHUNK) == []


def test_speech_stopped_clears_caller_speaking():
    eng = _engine()
    eng.on_speech_started()
    assert eng.caller_speaking is True
    assert eng.on_speech_stopped() == []
    assert eng.caller_speaking is False


def test_speech_started_with_no_active_response_is_noop():
    eng = _engine()
    assert eng.on_speech_started() == []  # nothing to truncate
    assert eng.caller_speaking is True


def test_played_ms_tracks_injected_clock():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 1.25)
    assert eng.played_ms() == 1250


def test_remaining_playback_ms_for_drain():
    eng = _engine()
    # Forward 2.0s of audio (PCM16 @ 24kHz → 2*24000*2 bytes) as one response.
    two_seconds = base64.b64encode(b"\x00\x01" * 24000 * 2).decode()
    eng.on_audio_delta("A", two_seconds)
    _advance(eng, 0.5)  # 0.5s already played → ~1.5s still queued
    assert eng.remaining_playback_ms(BROWSER_BYTES_PER_MS) == 1500


def test_clocks_return_zero_with_no_active_response():
    eng = _engine()
    assert eng.played_ms() == 0  # no response anchored yet
    assert eng.remaining_playback_ms(BROWSER_BYTES_PER_MS) == 0  # nothing queued → nothing to drain


def test_response_done_resets_leak_guard():
    eng = _engine()
    for part in ['{"name":', ' "end_call"}']:
        eng.on_text_delta(part, _TOOLS)
    assert eng.leak_guard.suppress_audio is True
    eng.on_response_done()
    assert eng.leak_guard.suppress_audio is False


def test_speaking_after_a_finished_response_does_not_truncate_it():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    _advance(eng, 3.0)
    eng.on_response_done()

    _advance(eng, 9.0)

    assert eng.on_speech_started() == []


def test_the_playback_clock_survives_response_done():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.on_response_done()

    assert eng.remaining_playback_ms(BROWSER_BYTES_PER_MS) > 0


def test_a_finished_response_is_not_reported_as_interrupted():
    eng = _engine()
    eng.on_audio_delta("A", _CHUNK)
    eng.on_response_done()

    eng.on_speech_started()

    assert eng.was_interrupted() is False
