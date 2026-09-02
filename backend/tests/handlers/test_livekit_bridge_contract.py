import orjson

from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.telephony import livekit_bridge as lb
from src.handlers.call_helpers.telephony.events import (
    TelephonyCallerVadEvent,
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
)
from src.handlers.call_helpers.telephony.livekit_provider import LiveKitProvider


class _CaptureWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_json(self, obj: dict) -> None:
        self.sent.append(obj)


def _parse(provider: LiveKitProvider, event: dict):
    return provider.parse_event(orjson.dumps(event).decode())


def test_start_event_sets_provider_stream_id():
    p = LiveKitProvider()
    parsed = _parse(p, lb.start_event("lk-room-7"))
    assert isinstance(parsed, TelephonyStreamStarted)
    assert p.stream_id == "lk-room-7"  # without this, send_mark never fires


def test_bridge_caller_audio_is_parsed_as_media_by_provider():
    pcm = b"\x10\x00" * 160  # 20ms @ 8k
    ev = lb.encode_media_for_ws(pcm, lb.TRACK_CALLER)
    parsed = _parse(LiveKitProvider(), ev)
    assert isinstance(parsed, TelephonyMediaReceived)
    assert parsed.audio_payload == ev["media"]["payload"]


async def test_provider_audio_is_decoded_by_bridge():
    pcm = b"\x20\x01" * 160
    payload = lb.encode_media_for_ws(pcm, lb.TRACK_CALLER)["media"]["payload"]
    ws = _CaptureWS()
    await LiveKitProvider().send_audio(ws, payload)
    decoded = lb.decode_media_from_ws(ws.sent[0])
    assert decoded == lb.decode_media_from_ws(lb.encode_media_for_ws(pcm, lb.TRACK_CALLER))


async def test_mark_round_trips_provider_to_bridge_to_provider():
    p = LiveKitProvider()
    ws = _CaptureWS()
    await p.send_mark(ws, "responsePart")  # provider -> bridge (nested under "mark")
    name = lb.mark_name(ws.sent[0])  # bridge reads the name (the real helper run_bridge uses)
    assert name == "responsePart"
    parsed = _parse(p, lb.mark_echo_event(name))  # bridge echo -> provider (flat "name")
    assert isinstance(parsed, TelephonyMarkReceived)
    assert parsed.name == "responsePart"


async def test_provider_clear_shape_matches_bridge_handler():
    ws = _CaptureWS()
    await LiveKitProvider().send_clear(ws)
    assert ws.sent[0].get("event") == "clear"  # bridge ws_to_room matches case "clear"


async def test_provider_vad_reset_shape_matches_bridge_handler():
    ws = _CaptureWS()
    await LiveKitProvider().send_reset_vad(ws)
    assert ws.sent == [{"event": "reset_vad"}]


def test_bridge_dtmf_is_parsed_by_provider():
    parsed = _parse(LiveKitProvider(), {"event": "dtmf", "digit": "7"})
    assert isinstance(parsed, TelephonyDTMFReceived)
    assert parsed.digit == "7"


def test_bridge_voice_transitions_are_parsed_by_provider():
    started = _parse(LiveKitProvider(), lb.voice_event(True))
    ended = _parse(LiveKitProvider(), lb.voice_event(False))
    pending = _parse(LiveKitProvider(), lb.silence_began_event())

    assert started == TelephonyCallerVadEvent(VadEvent.SPEECH_STARTED)
    assert ended == TelephonyCallerVadEvent(VadEvent.SPEECH_ENDED)
    assert pending == TelephonyCallerVadEvent(VadEvent.SILENCE_STARTED)
