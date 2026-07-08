import base64

import orjson
import pytest

from src.infrastructure import speechkit


class _FakeResp:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        pass


class _FakeClient:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_: object) -> bool:
        return False

    async def post(self, *_: object, **__: object) -> _FakeResp:
        return self._resp


def _ndjson(*objs: dict) -> str:
    return "\n".join(orjson.dumps(o).decode() for o in objs)


def _audio_line(data: bytes) -> dict:
    return {"result": {"audioChunk": {"data": base64.b64encode(data).decode()}}}


def _patch_client(monkeypatch, body: str) -> None:
    monkeypatch.setattr(speechkit.httpx, "AsyncClient", lambda **_: _FakeClient(_FakeResp(body)))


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
