import asyncio

import pytest
from yandex.cloud.ai.stt.v3 import stt_pb2, stt_service_pb2_grpc
from yandex_ai_studio_sdk._speechkit.speech_to_text.result.event import (
    SpeechToTextStreamingEventType,
)

from src.config import CONFIG
from src.infrastructure import transcription
from src.infrastructure.speechkit import STT_SERVICE_NAME, SpeechWord, get_ai_studio, speech_text_through
from src.infrastructure.transcription import (
    STT_LANGUAGE,
    ClipTranscriptionUsage,
    YandexTranscriptionStream,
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
    assert recognizer.closed.is_set()
    assert 0 < recognizer.deadline <= transcription.CLIP_TRANSCRIPTION_TIMEOUT_SECONDS + 0.1


async def test_speech_recognition_asks_yandex_not_to_log_the_audio(start_recognizer):
    recognizer = await start_recognizer(ClipRecognizer(False))

    await _recognize_clip(b"\x01\x00" * SAMPLE_RATE, SAMPLE_RATE)

    assert recognizer.metadata["x-data-logging-enabled"] == "false"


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
        def open(self, rate, timeout):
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
    assert usage == ClipTranscriptionUsage(submitted_bytes=len(pcm), sent_bytes=len(pcm), completed=True)


async def test_empty_or_unopened_clip_has_no_submitted_usage(monkeypatch):
    def unavailable():
        raise RuntimeError("No recognizer")

    monkeypatch.setattr(transcription, "get_speech_transcriber", unavailable)
    usage = ClipTranscriptionUsage()
    assert [segment async for segment in transcribe_clip(b"", SAMPLE_RATE, usage)] == []
    with pytest.raises(RuntimeError, match="No recognizer"):
        _ = [segment async for segment in transcribe_clip(FRAME, SAMPLE_RATE, usage)]
    assert usage == ClipTranscriptionUsage()


class StubBistream:
    def __init__(self, events: list) -> None:
        self.events = events
        self.written: list[bytes] = []
        self.finished = False

    async def write(self, pcm16: bytes) -> None:
        self.written.append(pcm16)

    async def done_writing(self) -> None:
        self.finished = True

    async def __aiter__(self):
        for event in self.events:
            yield event


class Word:
    def __init__(self, text: str) -> None:
        self.text = text


class Alternative:
    def __init__(self, spoken: str, refined: str | None = None) -> None:
        self.words = [Word(part) for part in spoken.split()]
        self.text = refined if refined is not None else spoken


class Alternatives:
    def __init__(self, spoken: str, refined: str | None = None) -> None:
        self.alternatives = [Alternative(spoken, refined)] if spoken else []


def event(kind: str, text: str):
    return SimpleEvent(SpeechToTextStreamingEventType(kind), Alternatives(text))


class SimpleEvent:
    def __init__(self, event_type, payload) -> None:
        self.event_type = event_type
        self.partial = payload if event_type is SpeechToTextStreamingEventType.partial else None
        self.final = payload if event_type is SpeechToTextStreamingEventType.final else None
        self.status_code = payload if event_type is SpeechToTextStreamingEventType.status_code else None


def stub_speechkit(monkeypatch, asked: dict, events: list | None = None) -> None:
    class Speechkit:
        AudioFormat = get_ai_studio().speechkit.AudioFormat

        def speech_to_text(self, **kwargs):
            asked.update(kwargs)
            return type("Handle", (), {"create_bistream": staticmethod(lambda timeout: StubBistream(events or []))})()

    monkeypatch.setattr(
        "src.infrastructure.transcription.get_ai_studio",
        lambda: type("Studio", (), {"speechkit": Speechkit()})(),
    )


async def collect(stream: YandexTranscriptionStream) -> list:
    return [update async for update in stream]


async def test_partials_and_finals_are_mapped_with_their_finality():
    stream = YandexTranscriptionStream(StubBistream([event("partial", "слушаю"), event("final", "слушаю вас")]))

    updates = await collect(stream)

    assert [(u.text, u.is_final) for u in updates] == [("слушаю", False), ("слушаю вас", True)]


async def test_a_revising_partial_is_passed_through_unchanged():
    stream = YandexTranscriptionStream(StubBistream([event("partial", "на день"), event("final", "на девять утра")]))

    updates = await collect(stream)

    assert [u.text for u in updates] == ["на день", "на девять утра"]
    assert not updates[-1].text.startswith(updates[0].text)


async def test_non_transcript_events_are_ignored():
    keep_alive = SimpleEvent(SpeechToTextStreamingEventType.status_code, Alternatives("не реплика"))
    stream = YandexTranscriptionStream(StubBistream([keep_alive, event("final", "готово")]))

    updates = await collect(stream)

    assert [u.text for u in updates] == ["готово"]


async def test_empty_transcripts_never_reach_the_handler():
    stream = YandexTranscriptionStream(StubBistream([event("partial", ""), event("final", "есть")]))

    updates = await collect(stream)

    assert [u.text for u in updates] == ["есть"]


async def test_audio_reaches_the_stream_and_finish_closes_the_write_side():
    stub = StubBistream([])
    stream = YandexTranscriptionStream(stub)

    await stream.send(FRAME)
    await stream.finish()

    assert stub.written == [FRAME]
    assert stub.finished


def test_word_tokens_are_used_rather_than_the_refinement():
    assert word_text(Alternatives("в девять утра", refined="В 9 утра")) == "в девять утра"


def test_an_empty_alternative_yields_no_text():
    assert word_text(Alternatives("")) == ""
    assert word_text(None) == ""


def test_the_configured_stt_endpoint_reaches_the_shared_client(monkeypatch):
    monkeypatch.setattr(CONFIG, "SPEECHKIT_STT_ENDPOINT", "fake-speechkit:9103")
    get_ai_studio.cache_clear()

    assert get_ai_studio()._client._service_map_override[STT_SERVICE_NAME] == "fake-speechkit:9103"


@pytest.mark.parametrize("rate", [8000, 24000])
def test_the_stream_is_opened_as_russian_mono_pcm_at_the_given_rate(monkeypatch, rate):
    asked: dict = {}
    stub_speechkit(monkeypatch, asked)

    get_speech_transcriber().open(rate, 10.0)

    assert asked["language_codes"] == [STT_LANGUAGE]
    assert asked["audio_format"].sample_rate_hertz == rate
    assert asked["audio_format"].channels == 1
