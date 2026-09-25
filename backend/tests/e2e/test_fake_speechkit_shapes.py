import pytest
from httpx import ASGITransport, AsyncClient
from yandex.cloud.ai.tts.v3 import tts_pb2

from tests.e2e.fake_speechkit import (
    CHUNK_BYTES,
    SILENT_FRAME,
    FakeSynthesizer,
    SpeechkitShape,
    build_control_app,
    synthesized_chunks,
)


def _request(rate: int = 8000) -> tts_pb2.UtteranceSynthesisRequest:
    return tts_pb2.UtteranceSynthesisRequest(
        text="Секунду",
        output_audio_spec=tts_pb2.AudioFormatOptions(
            raw_audio=tts_pb2.RawAudio(audio_encoding=tts_pb2.RawAudio.LINEAR16_PCM, sample_rate_hertz=rate)
        ),
    )


def test_shape_parsing_validates_chunks_and_audio(monkeypatch):
    monkeypatch.delenv("FAKE_SPEECHKIT_CHUNKS", raising=False)
    monkeypatch.delenv("FAKE_SPEECHKIT_AUDIO", raising=False)
    assert SpeechkitShape.parse({}) == SpeechkitShape(chunks=3, audio="silence")
    assert SpeechkitShape.parse({"chunks": "300", "audio": "speech"}).chunks == 300
    with pytest.raises(ValueError):
        SpeechkitShape.parse({"chunks": 0})
    with pytest.raises(ValueError):
        SpeechkitShape.parse({"audio": "music"})
    with pytest.raises(ValueError):
        SpeechkitShape.parse({"volume": 3})


def test_silent_and_voiced_shapes_produce_the_configured_length():
    silent = synthesized_chunks(_request(), SpeechkitShape(chunks=5, audio="silence"))
    assert silent == [SILENT_FRAME] * 5
    voiced = synthesized_chunks(_request(), SpeechkitShape(chunks=20, audio="speech"))
    assert len(voiced) == 20
    assert all(len(chunk) == CHUNK_BYTES for chunk in voiced)
    assert any(chunk != SILENT_FRAME for chunk in voiced)


async def test_the_control_endpoint_reshapes_the_synthesizer():
    synthesizer = FakeSynthesizer(SpeechkitShape(chunks=3, audio="silence"))
    transport = ASGITransport(app=build_control_app(synthesizer))
    async with AsyncClient(transport=transport, base_url="http://fake") as client:
        applied = await client.post("/shape", json={"chunks": 300, "audio": "speech"})
        assert applied.status_code == 200
        assert applied.json()["shape"] == {"chunks": 300, "audio": "speech"}
        assert synthesizer.shape.chunks == 300
        rejected = await client.post("/shape", json={"audio": "music"})
        assert rejected.status_code == 400
        assert synthesizer.shape.audio == "speech"
        assert (await client.get("/shape")).json()["requests"] == 0
