import base64

import orjson
import pytest

from src.infrastructure import speechkit


class _FakeResp:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code

    @property
    def is_error(self) -> bool:
        return self.status_code >= 400


class _FakeClient:
    def __init__(self, resp: _FakeResp, sent: list[dict]) -> None:
        self._resp = resp
        self._sent = sent

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False

    async def post(self, *_: object, content: bytes = b"", **__: object) -> _FakeResp:
        self._sent.append(orjson.loads(content))
        return self._resp


def _ndjson(*objs: dict) -> str:
    return "\n".join(orjson.dumps(o).decode() for o in objs)


def _audio_line(data: bytes) -> dict:
    return {"result": {"audioChunk": {"data": base64.b64encode(data).decode()}}}


def _patch_client(monkeypatch, body: str, status_code: int = 200) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(speechkit.httpx2, "AsyncClient", lambda **_: _FakeClient(_FakeResp(body, status_code), sent))
    return sent


async def test_synthesize_concatenates_audio_chunks(monkeypatch):
    _patch_client(monkeypatch, _ndjson(_audio_line(b"AAA"), _audio_line(b"BBB")))

    assert await speechkit.synthesize_speech("привет", "kirill", "strict") == b"AAABBB"


async def test_synthesize_raises_on_inband_error_frame(monkeypatch):
    _patch_client(monkeypatch, _ndjson(_audio_line(b"AAA"), {"error": {"message": "internal", "grpc_code": 13}}))

    with pytest.raises(RuntimeError, match="SpeechKit synthesis error"):
        await speechkit.synthesize_speech("привет", "kirill", "strict")


async def test_synthesize_raises_on_empty_stream(monkeypatch):
    _patch_client(monkeypatch, "")

    with pytest.raises(RuntimeError, match="no audio"):
        await speechkit.synthesize_speech("привет", "kirill", "strict")


async def test_synthesize_surfaces_error_body_not_just_status(monkeypatch):
    _patch_client(monkeypatch, '{"error":{"message":"Too long text"}}', status_code=400)

    with pytest.raises(RuntimeError, match="Too long text"):
        await speechkit.synthesize_speech("привет", "kirill", "strict")


async def test_always_opts_into_unsafe_mode(monkeypatch):
    sent = _patch_client(monkeypatch, _ndjson(_audio_line(b"AAA")))

    await speechkit.synthesize_speech("привет", "kirill", "strict")

    # Below tts/v3's 250-char limit the audio is byte-identical either way, so there is nothing to gate on.
    assert sent[0]["unsafeMode"] is True
