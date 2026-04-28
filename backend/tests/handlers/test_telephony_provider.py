from unittest.mock import AsyncMock

import orjson
import pytest

from src.enums.telephony import TelephonyProviderEnum
from src.handlers.call_helpers.telephony.events import (
    TelephonyDTMFReceived,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
    TelephonyStreamStopped,
)
from src.handlers.call_helpers.telephony.factory import create_telephony_control, create_telephony_provider
from src.handlers.call_helpers.telephony.twilio_control import TwilioControlClient
from src.handlers.call_helpers.telephony.twilio_provider import TwilioProvider
from src.handlers.call_helpers.telephony.voximplant_control import VoximplantControlClient
from src.handlers.call_helpers.telephony.voximplant_provider import VoximplantProvider


def _twilio_provider_with_stream() -> TwilioProvider:
    provider = TwilioProvider()
    provider.parse_event(orjson.dumps({"event": "start", "start": {"streamSid": "MZ123"}}).decode())
    return provider


def _voximplant_provider_with_stream() -> VoximplantProvider:
    provider = VoximplantProvider()
    provider.parse_event(orjson.dumps({"event": "start", "stream_id": "vox-session-42"}).decode())
    return provider


@pytest.mark.parametrize(
    "factory,provider_enum,expected_type",
    [
        (create_telephony_provider, TelephonyProviderEnum.TWILIO, TwilioProvider),
        (create_telephony_control, TelephonyProviderEnum.TWILIO, TwilioControlClient),
        (create_telephony_provider, TelephonyProviderEnum.VOXIMPLANT, VoximplantProvider),
        (create_telephony_control, TelephonyProviderEnum.VOXIMPLANT, VoximplantControlClient),
    ],
    ids=["twilio-provider", "twilio-control", "voximplant-provider", "voximplant-control"],
)
def test_factory_returns_correct_type(factory, provider_enum, expected_type):
    assert isinstance(factory(provider_enum), expected_type)


@pytest.mark.parametrize(
    "factory",
    [create_telephony_provider, create_telephony_control],
    ids=["provider", "control"],
)
def test_factory_rejects_invalid_provider_string(factory):
    with pytest.raises(ValueError):
        factory(TelephonyProviderEnum("nonexistent"))


@pytest.mark.parametrize(
    "raw_json,expected_type,expected_attrs",
    [
        (
            {"event": "start", "start": {"streamSid": "MZ123"}},
            TelephonyStreamStarted,
            {"stream_id": "MZ123"},
        ),
        (
            {"event": "media", "media": {"payload": "dGVzdA==", "timestamp": "42"}},
            TelephonyMediaReceived,
            {"audio_payload": "dGVzdA==", "timestamp": 42},
        ),
        (
            {"event": "stop"},
            TelephonyStreamStopped,
            {},
        ),
        (
            {"event": "mark", "mark": {"name": "audio-end-42"}},
            TelephonyMarkReceived,
            {"name": "audio-end-42"},
        ),
        (
            {"event": "dtmf", "dtmf": {"digit": "5"}},
            TelephonyDTMFReceived,
            {"digit": "5"},
        ),
    ],
    ids=["start", "media", "stop", "mark", "dtmf"],
)
def test_parse_event(raw_json, expected_type, expected_attrs):
    provider = TwilioProvider()
    event = provider.parse_event(orjson.dumps(raw_json).decode())

    assert isinstance(event, expected_type)
    for attr, value in expected_attrs.items():
        assert getattr(event, attr) == value


def test_parse_start_sets_stream_id():
    provider = TwilioProvider()
    assert provider.stream_id is None

    provider.parse_event(orjson.dumps({"event": "start", "start": {"streamSid": "MZ_abc"}}).decode())

    assert provider.stream_id == "MZ_abc"


@pytest.mark.parametrize(
    "raw",
    [
        orjson.dumps({"event": "connected"}).decode(),
        orjson.dumps({"type": "something"}).decode(),
        "not json at all",
        "{broken",
        "",
    ],
    ids=["unknown_event", "missing_event_key", "garbage", "truncated_json", "empty"],
)
def test_parse_event_returns_none(raw):
    assert TwilioProvider().parse_event(raw) is None


@pytest.mark.parametrize(
    "raw_json,expected_type,expected_attr,expected_value",
    [
        ({"event": "mark"}, TelephonyMarkReceived, "name", ""),
        ({"event": "dtmf"}, TelephonyDTMFReceived, "digit", ""),
    ],
    ids=["mark_no_nested", "dtmf_no_nested"],
)
def test_parse_event_missing_nested_fields(raw_json, expected_type, expected_attr, expected_value):
    event = TwilioProvider().parse_event(orjson.dumps(raw_json).decode())

    assert isinstance(event, expected_type)
    assert getattr(event, expected_attr) == expected_value


@pytest.mark.parametrize(
    "method,args,expected_json",
    [
        (
            "send_audio",
            ("base64audio==",),
            {"event": "media", "streamSid": "MZ123", "media": {"payload": "base64audio=="}},
        ),
        (
            "send_mark",
            ("response-end",),
            {"event": "mark", "streamSid": "MZ123", "mark": {"name": "response-end"}},
        ),
        (
            "send_clear",
            (),
            {"event": "clear", "streamSid": "MZ123"},
        ),
    ],
    ids=["audio", "mark", "clear"],
)
async def test_send_command(method, args, expected_json):
    provider = _twilio_provider_with_stream()
    ws = AsyncMock()

    result = await getattr(provider, method)(ws, *args)

    assert result is True
    ws.send_json.assert_called_once_with(expected_json)


@pytest.mark.parametrize("method,args", [("send_audio", ("x",)), ("send_mark", ("m",)), ("send_clear", ())])
async def test_send_command_returns_false_on_ws_error(method, args):
    provider = _twilio_provider_with_stream()
    ws = AsyncMock()
    ws.send_json.side_effect = RuntimeError("ws closed")

    result = await getattr(provider, method)(ws, *args)

    assert result is False


@pytest.mark.parametrize(
    "raw_json,expected_type,expected_attrs",
    [
        (
            {"event": "start", "stream_id": "vox-session-42"},
            TelephonyStreamStarted,
            {"stream_id": "vox-session-42"},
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
def test_voximplant_parse_event_envelope(raw_json, expected_type, expected_attrs):
    provider = VoximplantProvider()
    event = provider.parse_event(orjson.dumps(raw_json).decode())

    assert isinstance(event, expected_type)
    for attr, value in expected_attrs.items():
        assert getattr(event, attr) == value


def test_voximplant_media_frame():
    provider = VoximplantProvider()
    event = provider.parse_event(orjson.dumps({"media": {"payload": "dGVzdA=="}}).decode())

    assert isinstance(event, TelephonyMediaReceived)
    assert event.audio_payload == "dGVzdA=="
    # First frame → counter=1, timestamp = 1 * 20ms = 20.
    assert event.timestamp == 20


def test_voximplant_media_frame_with_explicit_timestamp():
    provider = VoximplantProvider()
    event = provider.parse_event(orjson.dumps({"media": {"payload": "YQ==", "timestamp": 500}}).decode())

    assert isinstance(event, TelephonyMediaReceived)
    assert event.timestamp == 500


def test_voximplant_media_frame_counter_increments():
    provider = VoximplantProvider()

    for i in range(1, 4):
        event = provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())
        assert isinstance(event, TelephonyMediaReceived)
        assert event.timestamp == i * 20


def test_voximplant_start_resets_frame_counter():
    provider = VoximplantProvider()

    # Send a few media frames to increment counter.
    provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())
    provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())

    # Start resets the counter.
    provider.parse_event(orjson.dumps({"event": "start", "stream_id": "new"}).decode())

    event = provider.parse_event(orjson.dumps({"media": {"payload": "YQ=="}}).decode())
    assert isinstance(event, TelephonyMediaReceived)
    assert event.timestamp == 20  # reset to 1 * 20


def test_voximplant_start_sets_stream_id():
    provider = VoximplantProvider()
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
def test_voximplant_parse_event_returns_none(raw):
    assert VoximplantProvider().parse_event(raw) is None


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
    ],
    ids=["audio", "mark", "clear"],
)
async def test_voximplant_send_command(method, args, expected_json):
    provider = _voximplant_provider_with_stream()
    ws = AsyncMock()

    result = await getattr(provider, method)(ws, *args)

    assert result is True
    ws.send_json.assert_called_once_with(expected_json)


@pytest.mark.parametrize("method,args", [("send_audio", ("x",)), ("send_mark", ("m",)), ("send_clear", ())])
async def test_voximplant_send_returns_false_on_ws_error(method, args):
    provider = _voximplant_provider_with_stream()
    ws = AsyncMock()
    ws.send_json.side_effect = RuntimeError("ws closed")

    result = await getattr(provider, method)(ws, *args)

    assert result is False
