import base64

import numpy as np
import orjson

from src.handlers.call_helpers.pcm_audio import pcm16_rms
from src.handlers.call_helpers.telephony import livekit_bridge as lb
from src.handlers.call_helpers.telephony.livekit_signing import SIGNATURE_HEADER, TIMESTAMP_HEADER, compute_signature

_SECRET_PATH = "src.handlers.call_helpers.telephony.livekit_bridge.CONFIG.LIVEKIT_WEBHOOK_SECRET"


def _sine_pcm8k(ms: int = 200, freq: int = 300) -> bytes:
    n = int(lb.SAMPLE_RATE * ms / 1000)
    t = np.arange(n) / lb.SAMPLE_RATE
    return (np.sin(2 * np.pi * freq * t) * 8000).astype(np.int16).tobytes()


def test_start_event_shape():
    assert lb.start_event("room-1") == {"event": "start", "stream_id": "room-1"}


def test_mark_echo_is_flat_name():
    assert lb.mark_echo_event("responsePart") == {"event": "mark", "name": "responsePart"}


def test_encode_media_shape_and_mulaw_size():
    pcm = _sine_pcm8k(ms=200)
    ev = lb.encode_media_for_ws(pcm, lb.TRACK_CALLER)
    assert "event" not in ev  # caller media must be bare {"media": ...}; an "event" key gets dropped
    mulaw = base64.b64decode(ev["media"]["payload"])
    assert len(mulaw) == len(pcm) // 2  # 1 byte/mulaw sample vs 2 bytes/pcm16 sample, same rate


def test_decode_media_round_trips_and_ignores_non_media():
    pcm = _sine_pcm8k(ms=200)
    back = lb.decode_media_from_ws(lb.encode_media_for_ws(pcm, lb.TRACK_CALLER))
    assert back is not None
    assert len(back) == len(pcm)  # pure mulaw round-trip — no resampling, same length
    assert pcm16_rms(back) > pcm16_rms(pcm) * 0.5  # energy preserved through mulaw companding
    assert lb.decode_media_from_ws({"event": "clear"}) is None
    assert lb.decode_media_from_ws({"event": "mark", "mark": {"name": "x"}}) is None


def test_build_inbound_request_signs_timestamp_and_body(monkeypatch):
    monkeypatch.setattr(_SECRET_PATH, "s3cr3t")
    body, headers = lb.build_inbound_request("+79991234567", "+74951234567", "room-9")
    assert orjson.loads(body) == {"caller": "+79991234567", "called": "+74951234567", "session_id": "room-9"}
    ts = headers[TIMESTAMP_HEADER]
    assert headers[SIGNATURE_HEADER] == compute_signature("s3cr3t", ts, body)  # signature covers ts + body


def test_build_inbound_request_unsigned_when_secret_unset(monkeypatch):
    monkeypatch.setattr(_SECRET_PATH, "")
    _, headers = lb.build_inbound_request("+7999", "+7495", "r")
    assert SIGNATURE_HEADER not in headers
    assert TIMESTAMP_HEADER not in headers


def test_split_stream_token_moves_token_out_of_url():
    clean, token = lb.split_stream_token("wss://host/api/webhook/call/abc/media-stream?token=xyz")
    assert token == "xyz"
    assert clean == "wss://host/api/webhook/call/abc/media-stream"  # token gone -> not logged in the URL


def test_split_stream_token_handles_no_token():
    clean, token = lb.split_stream_token("ws://localhost:8765")
    assert token == ""
    assert clean == "ws://localhost:8765"
