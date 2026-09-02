import asyncio
import time

import grpc
import pytest
from tests.e2e.fake_speechkit import EXPECTED_AUDIO, FakeSynthesizer, build_server
from yandex.cloud.ai.tts.v3 import tts_pb2, tts_service_pb2_grpc
from yandex.cloud.ai.tts.v3.tts_service_pb2_grpc import SynthesizerStub
from yandex_ai_studio_sdk._utils.grpc import StreamResponseIteratorMixin
from yandex_ai_studio_sdk._utils.proto import service_for_ctor

from src.config import CONFIG
from src.infrastructure import speechkit
from src.infrastructure.speechkit import (
    STT_SERVICE_NAME,
    TTS_INJECTED_TIMEOUT_SECONDS,
    TTS_PREVIEW_TIMEOUT_SECONDS,
    TTS_SERVICE_NAME,
    get_ai_studio,
    synthesize_injected_line,
    synthesize_preview_clip,
)
from src.infrastructure.yandex_sdk_compat import install_yandex_stream_callback_compatibility


def point_config_at(monkeypatch, port: int) -> None:
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TTS_ENDPOINT", f"127.0.0.1:{port}")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
    monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", CONFIG.YANDEX_API_KEY or "test-key")
    get_ai_studio.cache_clear()


async def serve_synthesizer(monkeypatch, servicer) -> grpc.aio.Server:
    server = grpc.aio.server()
    tts_service_pb2_grpc.add_SynthesizerServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    point_config_at(monkeypatch, port)
    return server


@pytest.fixture
async def synthesizer(monkeypatch):
    server, port, spy = build_server(0, "127.0.0.1")
    await server.start()
    point_config_at(monkeypatch, port)
    yield spy
    await server.stop(None)
    get_ai_studio.cache_clear()


def hints_of(request) -> dict:
    return {hint.WhichOneof("Hint"): getattr(hint, hint.WhichOneof("Hint")) for hint in request.hints}


async def test_a_preview_asks_for_an_mp3_container(synthesizer):
    audio = await synthesize_preview_clip("привет", "alena", "neutral")

    assert audio == EXPECTED_AUDIO
    assert synthesizer.requests[0].output_audio_spec.WhichOneof("AudioFormat") == "container_audio"


@pytest.mark.parametrize("sample_rate", [8000, 24000])
async def test_an_injected_line_asks_for_raw_pcm_at_exactly_that_rate(synthesizer, sample_rate):
    await synthesize_injected_line("привет", "alena", "neutral", sample_rate, TTS_INJECTED_TIMEOUT_SECONDS)

    raw = synthesizer.requests[0].output_audio_spec.raw_audio
    assert raw.sample_rate_hertz == sample_rate
    assert raw.audio_encoding == tts_pb2.RawAudio.LINEAR16_PCM


async def test_voice_and_role_reach_the_service(synthesizer):
    await synthesize_preview_clip("привет", "ermil", "good")

    hints = hints_of(synthesizer.requests[0])
    assert hints["voice"] == "ermil"
    assert hints["role"] == "good"


async def test_the_text_reaches_the_service_intact(synthesizer):
    await synthesize_injected_line("Вы на связи?", "alena", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert synthesizer.requests[0].text == "Вы на связи?"


async def test_loudness_is_normalised_so_injected_lines_match_the_call(synthesizer):
    await synthesize_injected_line("привет", "alena", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert synthesizer.requests[0].loudness_normalization_type == tts_pb2.UtteranceSynthesisRequest.LUFS


async def test_every_streamed_chunk_is_concatenated(synthesizer):
    audio = await synthesize_injected_line("привет", "alena", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert audio == EXPECTED_AUDIO


class SilentSynthesizer(FakeSynthesizer):
    async def UtteranceSynthesis(self, request, context):
        yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=b""))


class HungSynthesizer(FakeSynthesizer):
    async def UtteranceSynthesis(self, request, context):
        await asyncio.sleep(30)
        yield tts_pb2.UtteranceSynthesisResponse()


async def test_empty_audio_raises_instead_of_returning_silence(monkeypatch):
    server = await serve_synthesizer(monkeypatch, SilentSynthesizer())
    try:
        with pytest.raises(RuntimeError):
            await synthesize_preview_clip("привет", "alena", "neutral")
    finally:
        await server.stop(None)
        get_ai_studio.cache_clear()


async def test_the_deadline_actually_fires_on_a_hung_service(monkeypatch):
    server = await serve_synthesizer(monkeypatch, HungSynthesizer())
    try:
        started = time.monotonic()
        with pytest.raises(grpc.RpcError):
            await speechkit.synthesize("привет", "alena", "neutral", "mp3", 0.4)
        elapsed = time.monotonic() - started

        assert elapsed < 2.0
    finally:
        await server.stop(None)
        get_ai_studio.cache_clear()


async def test_a_live_call_gets_a_far_tighter_deadline_than_a_dashboard_preview(monkeypatch):
    seen: list[float] = []

    async def record(text: str, timeout: float):
        seen.append(timeout)
        raise RuntimeError("recorded the deadline; nothing further to synthesize")

    class Recorder:
        AudioFormat = get_ai_studio().speechkit.AudioFormat

        def text_to_speech(self, **kwargs):
            return type("Tts", (), {"run": staticmethod(record)})()

    monkeypatch.setattr(speechkit, "get_ai_studio", lambda: type("Studio", (), {"speechkit": Recorder()})())
    for call in (
        synthesize_injected_line("привет", "alena", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS),
        synthesize_preview_clip("привет", "alena", "neutral"),
    ):
        with pytest.raises(RuntimeError):
            await call

    assert seen == [TTS_INJECTED_TIMEOUT_SECONDS, TTS_PREVIEW_TIMEOUT_SECONDS]
    assert TTS_INJECTED_TIMEOUT_SECONDS < TTS_PREVIEW_TIMEOUT_SECONDS


def test_the_service_key_is_the_one_the_sdk_actually_looks_up():
    assert service_for_ctor(SynthesizerStub) == TTS_SERVICE_NAME


def test_the_configured_endpoint_and_tls_reach_the_sdk_client(monkeypatch):
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TTS_ENDPOINT", "fake-speechkit:9103")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
    get_ai_studio.cache_clear()

    client = get_ai_studio()._client

    assert client._service_map_override[TTS_SERVICE_NAME] == "fake-speechkit:9103"
    assert client._service_map_override[STT_SERVICE_NAME] == CONFIG.SPEECHKIT_STT_ENDPOINT
    assert client._verify is False


def test_retries_are_sized_for_a_caller_waiting_in_silence():
    get_ai_studio.cache_clear()
    interceptors = get_ai_studio()._client._interceptors
    policies = [interceptor._policy for interceptor in interceptors if hasattr(interceptor, "_policy")]

    assert policies
    for policy in policies:
        assert policy.max_attempts == 2
        assert policy.max_backoff <= 0.5
        assert [code.name for code in policy.retriable_codes] == ["UNAVAILABLE"]


def test_the_pinned_sdk_stream_callback_bug_is_silenced_at_the_provider_boundary(monkeypatch):
    def broken(_stream, _callback):
        raise NotImplementedError

    monkeypatch.setattr(
        "src.infrastructure.yandex_sdk_compat.package_version",
        lambda _package: "0.22.1",
    )
    monkeypatch.setattr(StreamResponseIteratorMixin, "add_done_callback", broken)

    assert install_yandex_stream_callback_compatibility() is True
    StreamResponseIteratorMixin.add_done_callback(object(), lambda _call: None)


def test_the_stream_callback_workaround_does_not_mask_a_future_sdk_implementation(monkeypatch):
    def future_implementation(_stream, _callback):
        return None

    monkeypatch.setattr(
        "src.infrastructure.yandex_sdk_compat.package_version",
        lambda _package: "0.23.0",
    )
    monkeypatch.setattr(StreamResponseIteratorMixin, "add_done_callback", future_implementation)

    assert install_yandex_stream_callback_compatibility() is False
    assert StreamResponseIteratorMixin.add_done_callback is future_implementation
