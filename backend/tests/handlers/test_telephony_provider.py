from unittest.mock import AsyncMock

import orjson
import pytest

from src.handlers.call_helpers.telephony.events import (
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
    TelephonyStreamStopped,
)
from src.handlers.call_helpers.telephony.livekit_provider import LiveKitProvider


def _livekit_provider_with_stream() -> LiveKitProvider:
    provider = LiveKitProvider()
    provider.parse_event(orjson.dumps({"event": "start", "stream_id": "lk-session-42"}).decode())
    return provider


@pytest.mark.parametrize(
    "raw_json,expected_type,expected_attrs",
    [
        (
            {"event": "start", "stream_id": "lk-session-42"},
            TelephonyStreamStarted,
            {"stream_id": "lk-session-42"},
        ),
        (
            {"event": "stop"},
            TelephonyStreamStopped,
            {},
        ),
        (
            {"event": "mark", "name": "audio-end-1"},
            TelephonyMarkReceived,
            {"name": "audio-end-1"},
        ),
        (
            {"event": "dtmf", "digit": "9"},
            TelephonyDTMFReceived,
            {"digit": "9"},
        ),
    ],
    ids=["start", "stop", "mark", "dtmf"],
)
def test_livekit_parse_event_envelope(raw_json, expected_type, expected_attrs):
    provider = LiveKitProvider()
    event = provider.parse_event(orjson.dumps(raw_json).decode())

    assert isinstance(event, expected_type)
    for attr, value in expected_attrs.items():
        assert getattr(event, attr) == value


def test_livekit_media_frame():
    provider = LiveKitProvider()
    event = provider.parse_event(orjson.dumps({"media": {"payload": "dGVzdA=="}}).decode())

    assert isinstance(event, TelephonyMediaReceived)
    assert event.audio_payload == "dGVzdA=="
    # First frame → counter=1, timestamp = 1 * 20ms = 20.
    assert event.timestamp == 20


def test_livekit_media_frame_with_explicit_timestamp():
    provider = LiveKitProvider()
    event = provider.parse_event(orjson.dumps({"media": {"payload": "YQ==", "timestamp": 500}}).decode())

    assert isinstance(event, TelephonyMediaReceived)
    assert event.timestamp == 500


def test_livekit_media_frame_counter_increments():
    provider = LiveKitProvider()

    for i in range(1, 4):
        event = provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())
        assert isinstance(event, TelephonyMediaReceived)
        assert event.timestamp == i * 20


def test_livekit_start_resets_frame_counter():
    provider = LiveKitProvider()

    # Send a few media frames to increment counter.
    provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())
    provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())

    # Start resets the counter.
    provider.parse_event(orjson.dumps({"event": "start", "stream_id": "new"}).decode())

    event = provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())
    assert isinstance(event, TelephonyMediaReceived)
    assert event.timestamp == 20  # reset to 1 * 20


def test_livekit_start_sets_stream_id():
    provider = LiveKitProvider()
    assert provider.stream_id is None

    provider.parse_event(orjson.dumps({"event": "start", "stream_id": "abc"}).decode())
    assert provider.stream_id == "abc"


@pytest.mark.parametrize(
    "raw",
    [
        "not json at all",
        "{broken",
        "",
        orjson.dumps({"something": "else"}).decode(),
        orjson.dumps({"event": "unknown_event_type"}).decode(),
    ],
    ids=["garbage", "truncated_json", "empty", "no_event_or_media", "unknown_event"],
)
def test_livekit_parse_event_returns_none(raw):
    assert LiveKitProvider().parse_event(raw) is None


@pytest.mark.parametrize(
    "method,args,expected_json",
    [
        (
            "send_audio",
            ("base64audio==",),
            {"event": "media", "media": {"payload": "base64audio=="}},
        ),
        (
            "send_mark",
            ("utterance-end",),
            {"event": "mark", "mark": {"name": "utterance-end"}},
        ),
        (
            "send_clear",
            (),
            {"event": "clear"},
        ),
        (
            "send_reset_vad",
            (),
            {"event": "reset_vad"},
        ),
    ],
    ids=["audio", "mark", "clear", "reset-vad"],
)
async def test_livekit_send_command(method, args, expected_json):
    provider = _livekit_provider_with_stream()
    ws = AsyncMock()

    result = await getattr(provider, method)(ws, *args)

    assert result is True
    ws.send_json.assert_called_once_with(expected_json)


@pytest.mark.parametrize(
    "method,args",
    [("send_audio", ("x",)), ("send_mark", ("m",)), ("send_clear", ()), ("send_reset_vad", ())],
)
async def test_livekit_send_returns_false_on_ws_error(method, args):
    provider = _livekit_provider_with_stream()
    ws = AsyncMock()
    ws.send_json.side_effect = RuntimeError("ws closed")

    result = await getattr(provider, method)(ws, *args)

    assert result is False
