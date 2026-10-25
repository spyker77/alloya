import asyncio
import contextlib
import time
from unittest.mock import AsyncMock, Mock

import grpc
import pytest
from fastapi import FastAPI
from yandex.cloud.ai.tts.v3 import tts_pb2
from yandex.cloud.ai.tts.v3.tts_service_pb2_grpc import SynthesizerStub
from yandex_ai_studio_sdk._utils.grpc import StreamResponseIteratorMixin
from yandex_ai_studio_sdk._utils.proto import service_for_ctor

from src import main
from src.config import CONFIG
from src.infrastructure import speechkit
from src.infrastructure.speechkit import (
    STT_SERVICE_NAME,
    TTS_INJECTED_TIMEOUT_SECONDS,
    TTS_SERVICE_NAME,
    BufferedSynthesisUsage,
    SpeechSynthesisError,
    StreamingSynthesisUsage,
    get_ai_studio,
    stream_speech,
    synthesize_injected_line,
    synthesize_preview_clip,
    synthesize_timed_line,
)
from src.infrastructure.yandex_sdk_compat import install_yandex_stream_callback_compatibility
from tests.e2e.fake_speechkit import (
    EXPECTED_AUDIO,
    RETRY_AUDIO_CHUNKS,
    FakeSynthesizer,
    FaultingSynthesizer,
    build_server,
)


class StreamingSynthesizer(FakeSynthesizer):
    def __init__(self, fail: grpc.StatusCode | None, empty: bool):
        super().__init__()
        self.fail = fail
        self.empty = empty
        self.closed = asyncio.Event()
        self.metadata = {}

    async def StreamSynthesis(self, request_iterator, context):
        self.metadata = dict(context.invocation_metadata())
        try:
            async for request in request_iterator:
                self.requests.append(request)
                if request.HasField("synthesis_input") and self.empty and self.fail:
                    await context.abort(self.fail, "injected failure before audio")
                if request.HasField("synthesis_input") and not self.empty:
                    yield tts_pb2.StreamSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=EXPECTED_AUDIO))
                    if self.fail:
                        await context.abort(self.fail, "injected failure")
        finally:
            self.closed.set()


async def test_streaming_synthesis_starts_before_the_last_text_and_accounts_submitted_input(start_synthesizer):
    service = await start_synthesizer(StreamingSynthesizer(None, False))
    first_heard = asyncio.Event()

    async def fragments():
        yield "Первый ответ. "
        await first_heard.wait()
        yield "Продолжение."

    usage = StreamingSynthesisUsage()
    chunks = []
    async with asyncio.timeout(2):
        async for pcm in stream_speech(fragments(), "sofia", "casual", 24000, 2, usage):
            chunks.append(pcm)
            first_heard.set()
    assert chunks == [EXPECTED_AUDIO, EXPECTED_AUDIO]
    assert usage.submitted_characters == len("Первый ответ. Продолжение.")
    assert usage.received_bytes == 2 * len(EXPECTED_AUDIO)
    assert usage.completed
    assert service.requests[0].options.model == "livetts"
    assert service.requests[0].options.output_audio_spec.raw_audio.sample_rate_hertz == 24000
    assert service.metadata["x-data-logging-enabled"] == "false"


@pytest.mark.parametrize(
    "fail,empty",
    [
        (grpc.StatusCode.UNAVAILABLE, False),
        (grpc.StatusCode.INTERNAL, False),
        (grpc.StatusCode.UNAVAILABLE, True),
        (grpc.StatusCode.INTERNAL, True),
        (grpc.StatusCode.DEADLINE_EXCEEDED, True),
        (grpc.StatusCode.PERMISSION_DENIED, True),
        (None, True),
    ],
)
async def test_streaming_synthesis_never_retries_an_audible_prefix(start_synthesizer, fail, empty):
    service = await start_synthesizer(StreamingSynthesizer(fail, empty))

    async def fragments():
        yield "Первый ответ."

    usage = StreamingSynthesisUsage()
    chunks = []
    with pytest.raises(SpeechSynthesisError) as raised:
        async for pcm in stream_speech(fragments(), "sofia", "casual", 8000, 2, usage):
            assert pcm == EXPECTED_AUDIO
            chunks.append(pcm)
    assert chunks == ([] if empty else [EXPECTED_AUDIO])
    assert not usage.completed
    assert isinstance(raised.value.__cause__, grpc.aio.AioRpcError if fail is not None else RuntimeError)
    if fail is not None:
        assert raised.value.__cause__.code() is fail
    assert speechkit.is_retryable_synthesis_error(raised.value) is (fail is grpc.StatusCode.UNAVAILABLE)
    assert sum(request.HasField("options") for request in service.requests) == 1
    await asyncio.wait_for(service.closed.wait(), 1)


async def test_stopping_streamed_speech_cancels_its_rpc_but_not_the_shared_channel(start_synthesizer):
    service = await start_synthesizer(StreamingSynthesizer(None, False))

    async def fragments():
        yield "Начало."
        await asyncio.Event().wait()

    usage = StreamingSynthesisUsage()
    async with contextlib.aclosing(stream_speech(fragments(), "sofia", "casual", 24000, 2, usage)) as speech:
        assert await anext(speech) == EXPECTED_AUDIO
    await asyncio.wait_for(service.closed.wait(), 1)
    assert not usage.completed
    assert (
        speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT).get_state() is not grpc.ChannelConnectivity.SHUTDOWN
    )


async def test_streaming_setup_failure_is_typed_without_submitting_or_retrying(monkeypatch):
    failure = RuntimeError("Channel unavailable")
    channel = Mock(side_effect=failure)
    monkeypatch.setattr(speechkit, "speechkit_channel", channel)

    async def fragments():
        yield "Ответ"

    usage = StreamingSynthesisUsage()
    with pytest.raises(SpeechSynthesisError) as raised:
        await anext(stream_speech(fragments(), "sofia", "casual", 24000, 2, usage))
    assert raised.value.__cause__ is failure
    assert not speechkit.is_retryable_synthesis_error(raised.value)
    assert usage == StreamingSynthesisUsage()
    channel.assert_called_once_with(CONFIG.SPEECHKIT_TTS_ENDPOINT)


def hints_of(request) -> dict:
    return {hint.WhichOneof("Hint"): getattr(hint, hint.WhichOneof("Hint")) for hint in request.hints}


class MetadataSynthesizer(FakeSynthesizer):
    def __init__(self) -> None:
        super().__init__()
        self.metadata: dict[str, str] = {}

    async def UtteranceSynthesis(self, request, context):
        self.metadata = dict(context.invocation_metadata())
        async for response in super().UtteranceSynthesis(request, context):
            yield response


async def test_speech_synthesis_asks_yandex_not_to_log_the_text(start_synthesizer):
    synthesizer = await start_synthesizer(MetadataSynthesizer())

    await synthesize_injected_line("привет", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert synthesizer.metadata["x-data-logging-enabled"] == "false"


async def test_a_preview_asks_for_an_mp3_container(synthesizer):
    audio = await synthesize_preview_clip("привет", "irina", "neutral")

    assert audio == EXPECTED_AUDIO
    assert synthesizer.requests[0].output_audio_spec.WhichOneof("AudioFormat") == "container_audio"


@pytest.mark.parametrize("sample_rate", [8000, 24000])
async def test_an_injected_line_asks_for_raw_pcm_at_exactly_that_rate(synthesizer, sample_rate):
    await synthesize_injected_line("привет", "irina", "neutral", sample_rate, TTS_INJECTED_TIMEOUT_SECONDS)

    raw = synthesizer.requests[0].output_audio_spec.raw_audio
    assert raw.sample_rate_hertz == sample_rate
    assert raw.audio_encoding == tts_pb2.RawAudio.LINEAR16_PCM


async def test_voice_and_role_reach_the_service(synthesizer):
    await synthesize_preview_clip("привет", "vasily", "good")

    hints = hints_of(synthesizer.requests[0])
    assert hints["voice"] == "vasily"
    assert hints["role"] == "good"


@pytest.mark.parametrize("voice,role", [("sofia", "casual"), ("denis", "neutral")])
async def test_every_injected_voice_uses_livetts(synthesizer, voice, role):
    speech = await synthesize_timed_line("Здравствуйте", voice, role, 24000, 2.0, BufferedSynthesisUsage())
    assert speech.data == EXPECTED_AUDIO
    assert speech.words == ()
    request = synthesizer.requests[0]
    assert request.model == "livetts"
    assert hints_of(request) == {"voice": voice, "role": role}


async def test_the_text_reaches_the_service_intact(synthesizer):
    await synthesize_injected_line("Вы на связи?", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert synthesizer.requests[0].text == "Вы на связи?"


async def test_loudness_is_normalised_so_injected_lines_match_the_call(synthesizer):
    await synthesize_injected_line("привет", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert synthesizer.requests[0].loudness_normalization_type == tts_pb2.UtteranceSynthesisRequest.LUFS


async def test_every_streamed_chunk_is_concatenated(synthesizer):
    audio = await synthesize_injected_line("привет", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert audio == EXPECTED_AUDIO


class TimedSynthesizer(FakeSynthesizer):
    async def UtteranceSynthesis(self, request, context):
        self.requests.append(request)
        for index, word in enumerate(("Стоимость", "3000")):
            yield tts_pb2.UtteranceSynthesisResponse(
                audio_chunk=tts_pb2.AudioChunk(data=RETRY_AUDIO_CHUNKS[index]),
                word_timings=[{"word": word, "start_ms": index * 200, "length_ms": 150}],
            )
            if len(self.requests) == 1:
                await context.abort(grpc.StatusCode.UNAVAILABLE, "retry timing evidence")


async def test_synthesis_timings_and_audio_belong_to_the_successful_attempt(start_synthesizer):
    service = await start_synthesizer(TimedSynthesizer())
    usage = BufferedSynthesisUsage()
    speech = await synthesize_timed_line("Стоимость 3000", "irina", "neutral", 8000, 2.0, usage)
    assert len(service.requests) == 2
    assert usage.attempts == [
        StreamingSynthesisUsage(len("Стоимость 3000"), len(RETRY_AUDIO_CHUNKS[0]), False),
        StreamingSynthesisUsage(len("Стоимость 3000"), sum(map(len, RETRY_AUDIO_CHUNKS[:2])), True),
    ]
    assert speech.data == b"".join(RETRY_AUDIO_CHUNKS[:2])
    assert speech.words == (speechkit.SpeechWord("Стоимость", 0, 150), speechkit.SpeechWord("3000", 200, 350))
    assert [speech.text_through(ms) for ms in (0, 149, 150, 349, 350)] == [
        "",
        "",
        "Стоимость",
        "Стоимость",
        "Стоимость 3000",
    ]


def test_missing_or_inconsistent_timing_never_guesses_a_spoken_prefix():
    for words in (
        (),
        (speechkit.SpeechWord("цена", 100, 100),),
        (speechkit.SpeechWord("цена", 100, 300), speechkit.SpeechWord("3000", 90, 400)),
        (speechkit.SpeechWord("цена", 100, 300), speechkit.SpeechWord("3000", 200, 250)),
    ):
        assert speechkit.SynthesizedSpeech(b"pcm", words).text_through(1000) == ""


def test_overlapping_word_estimates_retain_only_the_completed_prefix():
    words = (speechkit.SpeechWord("услуга", 833, 1333), speechkit.SpeechWord("окрашивания", 1260, 1800))
    assert [speechkit.speech_text_through(words, ms) for ms in (1200, 1400, 1900)] == [
        "",
        "услуга",
        "услуга окрашивания",
    ]


@pytest.mark.parametrize("fail_after", [0, 1, 2])
@pytest.mark.parametrize("sample_rate", [8000, 24000])
async def test_a_retry_discards_every_chunk_of_the_failed_attempt(start_synthesizer, fail_after, sample_rate):
    synthesizer = await start_synthesizer(FaultingSynthesizer(fail_after, 1, grpc.StatusCode.UNAVAILABLE))
    audio = await synthesize_injected_line("Проверка", "irina", "neutral", sample_rate, 2.0)

    assert audio == b"".join(RETRY_AUDIO_CHUNKS)
    assert len(synthesizer.requests) == 2


async def test_a_preview_also_discards_the_failed_attempt(start_synthesizer):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, grpc.StatusCode.UNAVAILABLE))

    audio = await synthesize_preview_clip("Проверка", "irina", "neutral")

    assert audio == b"".join(RETRY_AUDIO_CHUNKS)
    assert len(synthesizer.requests) == 2


async def test_two_failed_attempts_raise_without_returning_partial_audio(start_synthesizer):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 2, grpc.StatusCode.UNAVAILABLE))

    with pytest.raises(grpc.aio.AioRpcError) as error:
        await synthesize_preview_clip("Проверка", "irina", "neutral")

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
        await synthesize_preview_clip("Проверка", "irina", "neutral")

    assert error.value.code() == code
    assert len(synthesizer.requests) == 1


async def test_the_raw_sdk_stream_propagates_a_partial_failure_without_replaying_it(start_synthesizer):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, grpc.StatusCode.UNAVAILABLE))
    tts = get_ai_studio().speechkit.text_to_speech(voice="irina", audio_format="mp3")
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


class ConcurrentSynthesizer(FakeSynthesizer):
    def __init__(self, code: grpc.StatusCode | None) -> None:
        super().__init__()
        self.code = code
        self.started = {text: asyncio.Event() for text in ("Ответ", "Сбой")}
        self.release = {text: asyncio.Event() for text in self.started}
        self.failed_request_finished = asyncio.Event()

    async def UtteranceSynthesis(self, request, context):
        self.requests.append(request)
        if request.text == "Сбой":
            context.add_done_callback(lambda _: self.failed_request_finished.set())
            self.started[request.text].set()
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=RETRY_AUDIO_CHUNKS[0]))
            await self.release[request.text].wait()
            if self.code is not None:
                await context.abort(self.code, "request-scoped failure")
            await asyncio.Event().wait()
        else:
            if request.text in self.started:
                self.started[request.text].set()
                await self.release[request.text].wait()
            yield tts_pb2.UtteranceSynthesisResponse(audio_chunk=tts_pb2.AudioChunk(data=EXPECTED_AUDIO))


async def test_concurrent_synthesis_failures_are_request_scoped(start_synthesizer):
    for code in (None, grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.DEADLINE_EXCEEDED):
        for failure_first in (True, False):
            service = await start_synthesizer(ConcurrentSynthesizer(code))
            healthy = asyncio.create_task(synthesize_preview_clip("Ответ", "irina", "neutral"))
            await asyncio.wait_for(service.started["Ответ"].wait(), 1.0)
            failed = asyncio.create_task(
                synthesize_injected_line("Сбой", "irina", "neutral", 8000, 0.5 if code is None else 2.0)
            )
            try:
                await asyncio.wait_for(service.started["Сбой"].wait(), 1.0)
                if not failure_first:
                    service.release["Ответ"].set()
                    assert await asyncio.gather(healthy, return_exceptions=True) == [EXPECTED_AUDIO]
                service.release["Сбой"].set()
                with pytest.raises((TimeoutError, grpc.aio.AioRpcError)) as error:
                    await failed
                if code is not None:
                    assert error.value.code() == code
                service.release["Ответ"].set()
                assert await asyncio.gather(healthy, return_exceptions=True) == [EXPECTED_AUDIO]
                assert (
                    await synthesize_injected_line("Следующий ответ", "irina", "neutral", 24000, 1.0) == EXPECTED_AUDIO
                )
                assert sum(request.text == "Сбой" for request in service.requests) == (
                    speechkit.TTS_MAX_ATTEMPTS if code is grpc.StatusCode.UNAVAILABLE else 1
                )
            finally:
                healthy.cancel()
                failed.cancel()
                await asyncio.gather(healthy, failed, return_exceptions=True)


async def test_empty_audio_raises_without_retrying(start_synthesizer):
    synthesizer = await start_synthesizer(SilentSynthesizer())
    with pytest.raises(RuntimeError):
        await synthesize_preview_clip("привет", "irina", "neutral")

    assert len(synthesizer.requests) == 1


async def test_the_deadline_actually_fires_on_a_hung_service(start_synthesizer):
    synthesizer = await start_synthesizer(HungSynthesizer())
    started = time.monotonic()
    with pytest.raises((TimeoutError, grpc.RpcError)):
        await speechkit.synthesize("привет", "irina", "neutral", speechkit.MP3_FORMAT, 0.4, BufferedSynthesisUsage())

    assert time.monotonic() - started < 1.0
    await asyncio.wait_for(synthesizer.cancelled.wait(), 1.0)
    assert len(synthesizer.requests) == 1


async def test_synthesis_reuses_one_channel_instead_of_a_handshake_per_line(synthesizer, monkeypatch):
    built = []
    real = grpc.aio.insecure_channel
    monkeypatch.setattr(
        grpc.aio,
        "insecure_channel",
        lambda target, *args, **kwargs: built.append(target) or real(target, *args, **kwargs),
    )

    await synthesize_injected_line("раз", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)
    await synthesize_injected_line("два", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS)

    assert len(built) == 1
    assert len(synthesizer.requests) == 2


async def test_a_closed_channel_or_a_changed_endpoint_gets_a_fresh_one(synthesizer, monkeypatch):
    first = speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)
    assert speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT) is first

    await first.close()
    second = speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)
    assert second is not first

    monkeypatch.setattr(CONFIG, "SPEECHKIT_TTS_ENDPOINT", "127.0.0.1:1")
    assert speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT) is not second


async def test_a_reused_channel_recovers_after_the_server_restarts(monkeypatch):
    server, port, _ = build_server(0, "127.0.0.1")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TTS_ENDPOINT", f"127.0.0.1:{port}")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
    await server.start()
    try:
        channel = speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)
        assert await synthesize_preview_clip("До сбоя", "irina", "neutral") == EXPECTED_AUDIO
        await server.stop(None)
        with pytest.raises((TimeoutError, grpc.aio.AioRpcError)):
            await synthesize_injected_line("Во время сбоя", "irina", "neutral", 8000, 0.1)
        assert speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT) is channel

        replacement, replacement_port, service = build_server(port, "127.0.0.1")
        assert replacement_port == port
        await replacement.start()
        try:
            assert await synthesize_preview_clip("После сбоя", "irina", "neutral") == EXPECTED_AUDIO
            assert [request.text for request in service.requests] == ["После сбоя"]
            assert speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT) is channel
        finally:
            await replacement.stop(None)
    finally:
        await server.stop(None)


async def test_application_drains_calls_before_closing_synthesis(synthesizer, monkeypatch):
    monkeypatch.setattr(main.broker, "is_worker_process", True)
    for name in (
        "init_storage",
        "close_mcp_http_clients",
        "close_redis_pool",
        "close_exolve_http_client",
        "close_storage",
    ):
        monkeypatch.setattr(main, name, AsyncMock())
    for name in ("start", "stop"):
        monkeypatch.setattr(main.LiveConnectionManager, name, AsyncMock())

    async def drain(_manager):
        assert channel.get_state() is not grpc.ChannelConnectivity.SHUTDOWN
        assert await synthesize_preview_clip("При завершении", "irina", "neutral") == EXPECTED_AUDIO

    monkeypatch.setattr(main.ShutdownManager, "graceful_shutdown", drain)
    async with main.lifespan(FastAPI()):
        channel = speechkit.speechkit_channel(CONFIG.SPEECHKIT_TTS_ENDPOINT)
        assert await synthesize_preview_clip("До завершения", "irina", "neutral") == EXPECTED_AUDIO
    assert channel.get_state() is grpc.ChannelConnectivity.SHUTDOWN
    assert [request.text for request in synthesizer.requests] == ["До завершения", "При завершении"]


async def test_a_live_call_gets_a_far_tighter_deadline_than_a_dashboard_preview(start_synthesizer):
    synthesizer = await start_synthesizer(HungSynthesizer())
    for call in (
        synthesize_injected_line("привет", "irina", "neutral", 8000, TTS_INJECTED_TIMEOUT_SECONDS),
        synthesize_preview_clip("привет", "irina", "neutral"),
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
    for cancelled_first in (True, False) * 20:
        service = await start_synthesizer(ConcurrentSynthesizer(None))
        task = asyncio.create_task(synthesize_preview_clip("Сбой", "irina", "neutral"))
        healthy = asyncio.create_task(synthesize_preview_clip("Ответ", "irina", "neutral"))
        try:
            for started in service.started.values():
                await asyncio.wait_for(started.wait(), 1.0)
            if not cancelled_first:
                service.release["Ответ"].set()
                assert await asyncio.gather(healthy, return_exceptions=True) == [EXPECTED_AUDIO]
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(service.failed_request_finished.wait(), 1.0)
            service.release["Ответ"].set()
            assert await asyncio.gather(healthy, return_exceptions=True) == [EXPECTED_AUDIO]
            assert len(service.requests) == 2
        finally:
            task.cancel()
            healthy.cancel()
            await asyncio.gather(task, healthy, return_exceptions=True)


async def test_the_original_deadline_includes_retry_backoff(start_synthesizer, monkeypatch):
    synthesizer = await start_synthesizer(FaultingSynthesizer(1, 1, grpc.StatusCode.UNAVAILABLE))
    monkeypatch.setattr(speechkit, "TTS_RETRY_DELAY_SECONDS", 1.0)
    started = time.monotonic()
    usage = BufferedSynthesisUsage()

    with pytest.raises(TimeoutError):
        await speechkit.synthesize("Проверка", "irina", "neutral", speechkit.MP3_FORMAT, 0.2, usage)

    assert time.monotonic() - started < 0.8
    assert len(synthesizer.requests) == 1
    assert usage.attempts == [StreamingSynthesisUsage(len("Проверка"), len(RETRY_AUDIO_CHUNKS[0]), False)]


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
    await speechkit.synthesize("Проверка", "irina", "neutral", speechkit.MP3_FORMAT, 2.0, BufferedSynthesisUsage())

    first, retry = synthesizer.deadlines
    assert 0 < retry < first - 0.1


@pytest.mark.parametrize("failures", [1, 2])
async def test_buffered_synthesis_retains_each_submitted_attempt(start_synthesizer, failures, subtests):
    for prefix_chunks in (0, 1, 2):
        with subtests.test(prefix_chunks=prefix_chunks):
            service = await start_synthesizer(FaultingSynthesizer(prefix_chunks, failures, grpc.StatusCode.UNAVAILABLE))
            usage = BufferedSynthesisUsage()
            if failures == 1:
                speech = await synthesize_timed_line("Проверка", "irina", "neutral", 8000, 2.0, usage)
                assert speech.data == b"".join(RETRY_AUDIO_CHUNKS)
            else:
                with pytest.raises(grpc.aio.AioRpcError):
                    await synthesize_timed_line("Проверка", "irina", "neutral", 8000, 2.0, usage)
            assert len(service.requests) == len(usage.attempts) == 2
            failed_bytes = sum(map(len, RETRY_AUDIO_CHUNKS[:prefix_chunks]))
            assert usage.attempts == [
                StreamingSynthesisUsage(len("Проверка"), failed_bytes, False),
                StreamingSynthesisUsage(
                    len("Проверка"),
                    sum(map(len, RETRY_AUDIO_CHUNKS)) if failures == 1 else failed_bytes,
                    failures == 1,
                ),
            ]


async def test_cancelled_buffered_synthesis_retains_the_submitted_attempt(start_synthesizer):
    service = await start_synthesizer(HungSynthesizer())
    usage = BufferedSynthesisUsage()
    task = asyncio.create_task(synthesize_timed_line("Проверка", "irina", "neutral", 8000, 2.0, usage))
    try:
        await asyncio.wait_for(service.started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(service.cancelled.wait(), 1)
        assert usage.attempts == [StreamingSynthesisUsage(len("Проверка"), 0, False)]
        assert len(service.requests) == 1
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_buffered_synthesis_failure_before_submission_has_no_attempt(monkeypatch):
    def unavailable(endpoint):
        raise RuntimeError("No transport")

    monkeypatch.setattr(speechkit, "speechkit_channel", unavailable)
    usage = BufferedSynthesisUsage()
    with pytest.raises(RuntimeError, match="No transport"):
        await synthesize_timed_line("Проверка", "irina", "neutral", 8000, 2.0, usage)
    assert usage.attempts == []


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
