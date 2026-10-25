import asyncio

import grpc
import pytest
from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc

from src.config import CONFIG
from src.infrastructure import speechkit, transcription
from src.infrastructure.speechkit import SpeechWord, speech_text_through
from src.infrastructure.transcription import (
    STT_LANGUAGE,
    ClipTranscriptionUsage,
    RecognitionModeEnum,
    get_speech_transcriber,
    transcribe_clip,
    word_text,
)
from tests.e2e.fake_speechkit import alternative_update

SAMPLE_RATE = 8000
FRAME = b"\x00" * 640


class ClipRecognizer(stt_service_pb2_grpc.RecognizerServicer):
    def __init__(self, block: bool) -> None:
        self.block = block
        self.requests = []
        self.entered = asyncio.Event()
        self.closed = asyncio.Event()
        self.deadline = None
        self.metadata: dict[str, str] = {}

    async def RecognizeStreaming(self, request_iterator, context):
        self.deadline = context.time_remaining()
        self.metadata = dict(context.invocation_metadata())
        self.entered.set()
        try:
            async for request in request_iterator:
                self.requests.append(request)
            yield stt_pb2.StreamingResponse(partial=alternative_update("неполные слова"))
            if self.block:
                await asyncio.Event().wait()
            for index, phrase in enumerate(("первые слова", "вторая фраза")):
                alternative = alternative_update(phrase)
                for word_index, word in enumerate(alternative.alternatives[0].words):
                    word.start_time_ms = index * 400 + word_index * 200
                    word.end_time_ms = word.start_time_ms + 150
                yield stt_pb2.StreamingResponse(final=alternative)
        finally:
            self.closed.set()


class FinalThenStalledRecognizer(stt_service_pb2_grpc.RecognizerServicer):
    def __init__(self):
        self.closed = asyncio.Event()

    async def RecognizeStreaming(self, request_iterator, context):
        try:
            async for _ in request_iterator:
                pass
            alternative = alternative_update("готовая фраза")
            for index, word in enumerate(alternative.alternatives[0].words):
                word.start_time_ms = index * 200
                word.end_time_ms = word.start_time_ms + 150
            yield stt_pb2.StreamingResponse(final=alternative)
            await asyncio.Event().wait()
        finally:
            self.closed.set()


async def test_a_clip_exposes_finalized_words_before_its_stream_times_out(start_recognizer, monkeypatch):
    monkeypatch.setattr(transcription, "CLIP_TRANSCRIPTION_TIMEOUT_SECONDS", 1)
    recognizer = await start_recognizer(FinalThenStalledRecognizer())
    words = []
    with pytest.raises((TimeoutError, ExceptionGroup)):
        async for finalized in transcribe_clip(FRAME, SAMPLE_RATE, ClipTranscriptionUsage()):
            words.extend(finalized)
    assert words == [SpeechWord("готовая", 0, 150), SpeechWord("фраза", 200, 350)]
    await asyncio.wait_for(recognizer.closed.wait(), 1)


async def _recognize_clip(pcm, rate):
    return tuple([word async for segment in transcribe_clip(pcm, rate, ClipTranscriptionUsage()) for word in segment])


@pytest.mark.parametrize("rate", [8000, 24000])
async def test_clip_recognition_keeps_only_final_words_and_finishes_the_stream(start_recognizer, rate):
    recognizer = await start_recognizer(ClipRecognizer(False))
    pcm = b"\x01\x00" * rate

    result = await _recognize_clip(pcm, rate)

    assert result == tuple(
        SpeechWord(word, index * 200, index * 200 + 150)
        for index, word in enumerate(("первые", "слова", "вторая", "фраза"))
    )
    assert speech_text_through(result, 450) == "первые слова"
    assert b"".join(request.chunk.data for request in recognizer.requests) == pcm
    assert max(len(request.chunk.data) for request in recognizer.requests) == rate * 2 // 10
    assert (
        recognizer.requests[0].session_options.recognition_model.audio_processing_type
        == stt_pb2.RecognitionModelOptions.FULL_DATA
    )
    assert (
        recognizer.requests[0].session_options.recognition_model.text_normalization.text_normalization
        == stt_pb2.TextNormalizationOptions.TEXT_NORMALIZATION_DISABLED
    )
    assert recognizer.closed.is_set()
    assert 0 < recognizer.deadline <= transcription.CLIP_TRANSCRIPTION_TIMEOUT_SECONDS + 0.1


async def test_speech_recognition_asks_yandex_not_to_log_the_audio(start_recognizer):
    recognizer = await start_recognizer(ClipRecognizer(False))

    await _recognize_clip(b"\x01\x00" * SAMPLE_RATE, SAMPLE_RATE)

    assert recognizer.metadata["x-data-logging-enabled"] == "false"
    assert recognizer.metadata["authorization"] == "Api-Key test-key"
    assert recognizer.metadata["x-folder-id"] == CONFIG.YANDEX_FOLDER_ID


async def test_clip_deadline_and_cancellation_release_the_remote_stream(start_recognizer, monkeypatch, subtests):
    for cancelled in (False, True):
        with subtests.test(cancelled=cancelled):
            monkeypatch.setattr(transcription, "CLIP_TRANSCRIPTION_TIMEOUT_SECONDS", 0.1 if not cancelled else 5.0)
            recognizer = await start_recognizer(ClipRecognizer(True))
            task = asyncio.create_task(_recognize_clip(FRAME, SAMPLE_RATE))
            await asyncio.wait_for(recognizer.entered.wait(), 2)
            if cancelled:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancelled else (TimeoutError, ExceptionGroup)):
                await task
            await asyncio.wait_for(recognizer.closed.wait(), 1)


async def test_clip_progress_retains_submission_after_cancellation(monkeypatch):
    entered, closed = asyncio.Event(), asyncio.Event()

    class PendingStream:
        async def send(self, pcm):
            assert pcm == FRAME
            entered.set()
            await asyncio.Event().wait()

        async def finish(self):
            pytest.fail("Cancelled send cannot finish")

        async def __aiter__(self):
            try:
                await asyncio.Event().wait()
                yield
            finally:
                closed.set()

    class Transcriber:
        def open(self, rate, timeout, mode):
            assert mode is RecognitionModeEnum.CLIP
            assert rate == SAMPLE_RATE
            return PendingStream()

    monkeypatch.setattr(transcription, "get_speech_transcriber", Transcriber)
    usage = ClipTranscriptionUsage()

    async def recognize():
        return [segment async for segment in transcribe_clip(FRAME, SAMPLE_RATE, usage)]

    task = asyncio.create_task(recognize())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
        assert usage == ClipTranscriptionUsage(submitted_bytes=len(FRAME), sent_bytes=0, completed=False)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_completed_clip_progress_counts_only_the_audio_sent(start_recognizer):
    recognizer = await start_recognizer(ClipRecognizer(False))
    pcm = FRAME * 5
    usage = ClipTranscriptionUsage()
    words = [word async for segment in transcribe_clip(pcm, SAMPLE_RATE, usage) for word in segment]
    assert [word.text for word in words] == ["первые", "слова", "вторая", "фраза"]
    assert b"".join(request.chunk.data for request in recognizer.requests) == pcm
    assert usage == ClipTranscriptionUsage(
        submitted_bytes=len(pcm), sent_bytes=len(pcm), send_finished=True, completed=True
    )


async def test_empty_or_unopened_clip_has_no_submitted_usage(monkeypatch):
    def unavailable():
        raise RuntimeError("No recognizer")

    monkeypatch.setattr(transcription, "get_speech_transcriber", unavailable)
    usage = ClipTranscriptionUsage()
    assert [segment async for segment in transcribe_clip(b"", SAMPLE_RATE, usage)] == []
    with pytest.raises(RuntimeError, match="No recognizer"):
        _ = [segment async for segment in transcribe_clip(FRAME, SAMPLE_RATE, usage)]
    assert usage == ClipTranscriptionUsage()


class RecognitionCall:
    def __init__(self, channel):
        self.channel = channel
        self.requests = []
        self.cancelled = False
        self.half_closes = 0
        self.writing_options = False
        self.finished = asyncio.Event()
        self.read_entered = asyncio.Event()
        self.events = iter(channel.events)

    async def write(self, request):
        kind = request.WhichOneof("Event")
        assert not self.writing_options, "Audio overlapped the options write"
        self.requests.append(request)
        if kind == "session_options":
            self.writing_options = True
            self.channel.options_entered.set()
            try:
                await self.channel.options_release.wait()
                if self.channel.failure == "options":
                    raise RuntimeError("Options failed")
            finally:
                self.writing_options = False
        elif self.channel.failure == "audio":
            raise RuntimeError("Audio failed")

    async def done_writing(self):
        self.half_closes += 1
        if self.channel.failure == "finish":
            raise RuntimeError("Half-close failed")
        self.finished.set()

    async def read(self):
        self.read_entered.set()
        await self.finished.wait()
        if self.channel.failure == "read":
            raise RuntimeError("Read failed")
        return next(self.events, grpc.aio.EOF)

    def cancel(self):
        self.cancelled = True
        self.finished.set()
        return True


class RecognitionChannel:
    def __init__(self, events):
        self.events = events
        self.calls = []
        self.arguments = []
        self.options_entered = asyncio.Event()
        self.options_release = asyncio.Event()
        self.options_release.set()
        self.failure = None
        self.closed = False

    def stream_stream(self, path, **kwargs):
        assert path == "/speechkit.stt.v3.Recognizer/RecognizeStreaming"

        def create(**arguments):
            self.arguments.append(arguments)
            call = RecognitionCall(self)
            self.calls.append(call)
            return call

        return create

    def get_state(self):
        return grpc.ChannelConnectivity.SHUTDOWN if self.closed else grpc.ChannelConnectivity.READY

    async def close(self):
        self.closed = True


def _stub_recognizer(monkeypatch, events):
    channel = RecognitionChannel(events)
    targets = []
    monkeypatch.setattr(CONFIG, "SPEECHKIT_STT_ENDPOINT", "127.0.0.1:9103")
    monkeypatch.setattr(CONFIG, "SPEECHKIT_TLS", False)
    monkeypatch.setattr(CONFIG, "YANDEX_API_KEY", "test-key")
    monkeypatch.setattr(grpc.aio, "insecure_channel", lambda target, **kwargs: targets.append(target) or channel)
    return channel, targets


def _event(kind, text):
    response = stt_pb2.StreamingResponse()
    getattr(response, kind).CopyFrom(alternative_update(text))
    return response


async def _collect(stream):
    return [update async for update in stream]


async def _write(stream):
    await stream.send(FRAME)
    await stream.finish()


async def test_partials_and_finals_are_mapped_with_their_finality(monkeypatch):
    _stub_recognizer(monkeypatch, [_event("partial", "слушаю"), _event("final", "слушаю вас")])
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    await stream.finish()

    updates = await _collect(stream)

    assert [(u.text, u.is_final) for u in updates] == [("слушаю", False), ("слушаю вас", True)]


async def test_a_revising_partial_is_passed_through_unchanged(monkeypatch):
    _stub_recognizer(monkeypatch, [_event("partial", "на день"), _event("final", "на девять утра")])
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    await stream.finish()

    updates = await _collect(stream)

    assert [u.text for u in updates] == ["на день", "на девять утра"]
    assert not updates[-1].text.startswith(updates[0].text)


async def test_non_transcript_events_are_ignored(monkeypatch):
    _stub_recognizer(
        monkeypatch,
        [
            stt_pb2.StreamingResponse(status_code=stt_pb2.StatusCode()),
            stt_pb2.StreamingResponse(
                final_refinement=stt_pb2.FinalRefinement(normalized_text=alternative_update("не реплика"))
            ),
            _event("final", "готово"),
        ],
    )
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    await stream.finish()

    updates = await _collect(stream)

    assert [u.text for u in updates] == ["готово"]


async def test_empty_transcripts_never_reach_the_handler(monkeypatch):
    _stub_recognizer(monkeypatch, [_event("partial", ""), _event("final", "есть")])
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    await stream.finish()

    assert [u.text for u in await _collect(stream)] == ["есть"]


async def test_audio_reaches_the_stream_and_finish_closes_the_write_side(monkeypatch):
    channel, _ = _stub_recognizer(monkeypatch, [])
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)

    await stream.send(FRAME)
    await stream.finish()
    assert await _collect(stream) == []

    (call,) = channel.calls
    assert [request.WhichOneof("Event") for request in call.requests] == ["session_options", "chunk"]
    assert call.requests[1].chunk.data == FRAME
    assert call.finished.is_set() and call.cancelled


def test_word_tokens_are_used_rather_than_the_refinement():
    alternatives = alternative_update("в девять утра")
    alternatives.alternatives[0].text = "В 9 утра"
    assert word_text(alternatives) == "в девять утра"


def test_an_empty_alternative_yields_no_text():
    assert word_text(stt_pb2.AlternativeUpdate()) == ""
    assert word_text(None) == ""


@pytest.mark.parametrize("rate", [8000, 24000])
async def test_the_stream_is_opened_as_russian_mono_pcm_at_the_given_rate(monkeypatch, rate):
    channel, targets = _stub_recognizer(monkeypatch, [])
    stream = get_speech_transcriber().open(rate, 10.0, RecognitionModeEnum.LIVE)
    assert not channel.calls

    await stream.send(FRAME)
    await stream.finish()
    await _collect(stream)

    expected = stt_pb2.StreamingRequest(
        session_options=stt_pb2.StreamingOptions(
            recognition_model=stt_pb2.RecognitionModelOptions(
                audio_format=stt_pb2.AudioFormatOptions(
                    raw_audio=stt_pb2.RawAudio(
                        audio_encoding=stt_pb2.RawAudio.LINEAR16_PCM,
                        sample_rate_hertz=rate,
                    ),
                ),
                text_normalization=stt_pb2.TextNormalizationOptions(
                    text_normalization=stt_pb2.TextNormalizationOptions.TEXT_NORMALIZATION_DISABLED,
                ),
                language_restriction=stt_pb2.LanguageRestrictionOptions(
                    restriction_type=stt_pb2.LanguageRestrictionOptions.WHITELIST,
                    language_code=["ru-RU"],
                ),
                audio_processing_type=stt_pb2.RecognitionModelOptions.REAL_TIME,
            ),
            recognition_classifier=stt_pb2.RecognitionClassifierOptions(),
            speaker_labeling=stt_pb2.SpeakerLabelingOptions(),
        ),
    )
    assert channel.calls[0].requests[0].SerializeToString(deterministic=True) == expected.SerializeToString(
        deterministic=True
    )
    assert expected.session_options.recognition_model.language_restriction.language_code == [STT_LANGUAGE]
    assert targets == ["127.0.0.1:9103"]
    assert channel.arguments[0]["timeout"] == 10.0
    assert channel.arguments[0].get("wait_for_ready") is None
    metadata = dict(channel.arguments[0]["metadata"])
    assert metadata["authorization"] == "Api-Key test-key"
    assert metadata["x-data-logging-enabled"] == "false"
    assert metadata["x-folder-id"] == CONFIG.YANDEX_FOLDER_ID


@pytest.mark.parametrize("reader_first", [True, False])
async def test_initial_reader_and_writer_send_options_once_before_audio(monkeypatch, reader_first):
    channel, _ = _stub_recognizer(monkeypatch, [_event("final", "готово")])
    channel.options_release.clear()
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    second_started = asyncio.Event()
    heard = []

    async def read(second):
        if second:
            second_started.set()
        heard.extend(await _collect(stream))

    async def write(second):
        if second:
            second_started.set()
        await _write(stream)

    async with asyncio.timeout(1), asyncio.TaskGroup() as tasks:
        tasks.create_task(read(False) if reader_first else write(False))
        await channel.options_entered.wait()
        tasks.create_task(write(True) if reader_first else read(True))
        await second_started.wait()
        channel.options_release.set()

    (call,) = channel.calls
    assert [request.WhichOneof("Event") for request in call.requests] == ["session_options", "chunk"]
    assert call.requests[1].chunk.data == FRAME
    assert [(item.text, item.is_final) for item in heard] == [("готово", True)]
    assert not channel.closed


@pytest.mark.parametrize("reader_first", [True, False])
async def test_cancelled_initialization_cancels_without_cleanup_writes_or_reopening(monkeypatch, reader_first):
    channel, _ = _stub_recognizer(monkeypatch, [])
    channel.options_release.clear()
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    second_started = asyncio.Event()

    async def second():
        second_started.set()
        return await (_write(stream) if reader_first else _collect(stream))

    first = asyncio.create_task(_collect(stream) if reader_first else _write(stream))
    following = None
    try:
        await asyncio.wait_for(channel.options_entered.wait(), 1)
        following = asyncio.create_task(second())
        await asyncio.wait_for(second_started.wait(), 1)
        first.cancel()
        following.cancel()
        await asyncio.wait_for(asyncio.gather(first, following, return_exceptions=True), 1)
        (call,) = channel.calls
        assert call.cancelled
        assert [request.WhichOneof("Event") for request in call.requests] == ["session_options"]
        assert call.half_closes == 0
        for operation in (lambda: stream.send(FRAME), stream.finish, lambda: _collect(stream)):
            with pytest.raises(ConnectionError):
                await operation()
        assert len(channel.calls) == 1
        assert len(call.requests) == 1
        assert not channel.closed
    finally:
        channel.options_release.set()
        first.cancel()
        if following is not None:
            following.cancel()
        pending = [first] if following is None else [first, following]
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.parametrize("failure", ["options", "audio", "finish", "read"])
async def test_a_failed_recognition_stream_cancels_and_cannot_restart(monkeypatch, failure):
    channel, _ = _stub_recognizer(monkeypatch, [])
    channel.failure = failure
    stream = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)

    with pytest.raises(RuntimeError):
        if failure == "read":
            await stream.finish()
            await _collect(stream)
        elif failure == "finish":
            await stream.finish()
        else:
            await stream.send(FRAME)

    (call,) = channel.calls
    assert call.cancelled
    for operation in (lambda: stream.send(FRAME), stream.finish, lambda: _collect(stream)):
        with pytest.raises(ConnectionError):
            await operation()
    assert len(channel.calls) == 1


async def test_cancelling_one_stream_preserves_the_shared_channel_and_its_sibling(monkeypatch):
    channel, targets = _stub_recognizer(monkeypatch, [_event("final", "соседний ответ")])
    first = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    sibling = get_speech_transcriber().open(SAMPLE_RATE, 10, RecognitionModeEnum.LIVE)
    await first.send(FRAME)
    reading = asyncio.create_task(_collect(first))
    await asyncio.wait_for(channel.calls[0].read_entered.wait(), 1)

    await sibling.send(FRAME)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert channel.calls[0].cancelled
    assert not channel.calls[1].cancelled and not channel.closed

    await sibling.finish()
    assert [item.text for item in await _collect(sibling)] == ["соседний ответ"]
    assert targets == ["127.0.0.1:9103"]
    await speechkit.close_speechkit_channels()
    assert channel.closed
