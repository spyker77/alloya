import asyncio
import time

import grpc
import pytest
from tests.e2e.fake_speechkit import EXPECTED_AUDIO, RETRY_AUDIO_CHUNKS, FakeSynthesizer, FaultingSynthesizer
from yandex.cloud.ai.tts.v3 import tts_pb2
from yandex.cloud.ai.tts.v3.tts_service_pb2_grpc import SynthesizerStub
from yandex_ai_studio_sdk._utils.grpc import StreamResponseIteratorMixin
from yandex_ai_studio_sdk._utils.proto import service_for_ctor

from src.config import CONFIG
from src.infrastructure import speechkit
from src.infrastructure.speechkit import (
    STT_SERVICE_NAME,
    TTS_INJECTED_TIMEOUT_SECONDS,
    TTS_SERVICE_NAME,
    get_ai_studio,
    synthesize_injected_line,
    synthesize_preview_clip,
)
from src.infrastructure.yandex_sdk_compat import install_yandex_stream_callback_compatibility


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


@pytest.mark.parametrize("fail_after", [0, 1, 2])
@pytest.mark.parametrize("sample_rate", [8000, 24000])
async def test_a_retry_discards_every_chunk_of_the_failed_attempt(start_synthesizer, fail_after, sample_rate):
    synthesizer = await start_synthesizer(FaultingSynthesizer(fail_after, 1, grpc.StatusCode.UNAVAILABLE))
    audio = await synthesize_injected_line("Проверка", "alena", "neutral", sample_rate, 2.0)

    assert audio == b"".join(RETRY_AUDIO_CHUNKS)
    assert len(synthesizer.requests) == 2


async def test_a_preview_also_discards_the_failed_attempt(start_synthesizer):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, grpc.StatusCode.UNAVAILABLE))

    audio = await synthesize_preview_clip("Проверка", "alena", "neutral")

    assert audio == b"".join(RETRY_AUDIO_CHUNKS)
    assert len(synthesizer.requests) == 2


async def test_two_failed_attempts_raise_without_returning_partial_audio(start_synthesizer):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 2, grpc.StatusCode.UNAVAILABLE))

    with pytest.raises(grpc.aio.AioRpcError) as error:
        await synthesize_preview_clip("Проверка", "alena", "neutral")

    assert error.value.code() == grpc.StatusCode.UNAVAILABLE
    assert len(synthesizer.requests) == 2


@pytest.mark.parametrize(
    "code",
    [
        grpc.StatusCode.INVALID_ARGUMENT,
        grpc.StatusCode.PERMISSION_DENIED,
        grpc.StatusCode.RESOURCE_EXHAUSTED,
        grpc.StatusCode.DEADLINE_EXCEEDED,
    ],
)
async def test_a_permanent_failure_never_retries_even_after_audio(start_synthesizer, code):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, code))

    with pytest.raises(grpc.aio.AioRpcError) as error:
        await synthesize_preview_clip("Проверка", "alena", "neutral")

    assert error.value.code() == code
    assert len(synthesizer.requests) == 1


async def test_the_raw_sdk_stream_propagates_a_partial_failure_without_replaying_it(start_synthesizer):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, grpc.StatusCode.UNAVAILABLE))
    tts = get_ai_studio().speechkit.text_to_speech(voice="alena", audio_format="mp3")
    stream = tts.run_stream("Проверка", timeout=2.0)
    first = await anext(stream)

    with pytest.raises(grpc.aio.AioRpcError):
        await anext(stream)

    assert first.data == RETRY_AUDIO_CHUNKS[0]
    assert len(synthesizer.requests) == 1


class SilentSynthesizer(FakeSynthesizer):
    async def UtteranceSynthesis(self, request, context):
        self.requests.append(request)
        yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=b""))


class HungSynthesizer(FakeSynthesizer):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.deadlines = []

    async def UtteranceSynthesis(self, request, context):
        self.requests.append(request)
        self.deadlines.append(context.time_remaining())
        self.started.set()
        try:
            await asyncio.Event().wait()
            yield tts_pb2.UtteranceSynthesisResponse()
        finally:
            self.cancelled.set()


async def test_empty_audio_raises_without_retrying(start_synthesizer):
    synthesizer = await start_synthesizer(SilentSynthesizer())
    with pytest.raises(RuntimeError):
        await synthesize_preview_clip("привет", "alena", "neutral")

    assert len(synthesizer.requests) == 1


async def test_the_deadline_actually_fires_on_a_hung_service(start_synthesizer):
    synthesizer = await start_synthesizer(HungSynthesizer())
    started = time.monotonic()
    with pytest.raises((TimeoutError, grpc.RpcError)):
        await speechkit.synthesize("привет", "alena", "neutral", "mp3", 0.4)

    assert time.monotonic() - started < 1.0
    await asyncio.wait_for(synthesizer.cancelled.wait(), 1.0)
    assert len(synthesizer.requests) == 1


async def test_a_live_call_gets_a_far_tighter_deadline_than_a_dashboard_preview(start_synthesizer):
    synthesizer = await start_synthesizer(HungSynthesizer())
    for call in (
        synthesize_injected_line("привет", "alena", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS),
        synthesize_preview_clip("привет", "alena", "neutral"),
    ):
        synthesizer.started.clear()
        task = asyncio.create_task(call)
        await asyncio.wait_for(synthesizer.started.wait(), 1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    injected, preview = synthesizer.deadlines
    assert 1.0 < injected <= 2.1
    assert 7.0 < preview <= 8.1


async def test_cancelling_a_call_cancels_synthesis_without_retrying(start_synthesizer):
    synthesizer = await start_synthesizer(HungSynthesizer())
    task = asyncio.create_task(synthesize_preview_clip("Проверка", "alena", "neutral"))
    await asyncio.wait_for(synthesizer.started.wait(), 1.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.wait_for(synthesizer.cancelled.wait(), 1.0)
    assert len(synthesizer.requests) == 1


async def test_the_original_deadline_includes_retry_backoff(start_synthesizer, monkeypatch):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, grpc.StatusCode.UNAVAILABLE))
    monkeypatch.setattr(speechkit, "TTS_RETRY_DELAY_SECONDS", 1.0)
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        await speechkit.synthesize("Проверка", "alena", "neutral", "mp3", 0.2)

    assert time.monotonic() - started < 0.8
    assert len(synthesizer.requests) == 1


async def test_a_retry_receives_only_the_remaining_deadline(start_synthesizer):
    class RetrySynthesizer(FaultingSynthesizer):
        def __init__(self) -> None:
            super().__init__(1, 1, grpc.StatusCode.UNAVAILABLE)
            self.deadlines = []

        async def UtteranceSynthesis(self, request, context):
            self.deadlines.append(context.time_remaining())
            async for chunk in super().UtteranceSynthesis(request, context):
                yield chunk

    synthesizer = await start_synthesizer(RetrySynthesizer())
    await speechkit.synthesize("Проверка", "alena", "neutral", "mp3", 2.0)

    first, retry = synthesizer.deadlines
    assert 0 < retry < first - 0.1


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
