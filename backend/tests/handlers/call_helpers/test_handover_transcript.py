import asyncio

import pytest

from src.ai.models import STT_BILLING_BLOCK_SECONDS
from src.enums.telephony import AudioSourceEnum, SpeakerEnum
from src.handlers.call_helpers import handover_transcript
from src.handlers.call_helpers.handover_transcript import (
    PCM16_BYTES_PER_SAMPLE,
    HandoverTranscriber,
)
from src.infrastructure.transcription import RecognitionModeEnum, TranscriptUpdate

SAMPLE_RATE = 8000
BYTES_PER_SECOND = SAMPLE_RATE * PCM16_BYTES_PER_SAMPLE
FRAME = b"\x01\x02" * 320


class RecordingStream:
    def __init__(
        self,
        updates: list[TranscriptUpdate] | None = None,
        after_finish: list[TranscriptUpdate] | None = None,
        fail_on_send: bool = False,
        block_sends: bool = False,
    ) -> None:
        self.updates = updates or []
        self.after_finish = after_finish or []
        self.fail_on_send = fail_on_send
        self.block_sends = block_sends
        self.written: list[bytes] = []
        self.finished = asyncio.Event()

    async def send(self, pcm16: bytes) -> None:
        if self.fail_on_send:
            raise RuntimeError("stream died mid-call")
        if self.block_sends:
            await asyncio.Event().wait()
        self.written.append(pcm16)

    async def finish(self) -> None:
        self.finished.set()

    async def __aiter__(self):
        for update in self.updates:
            yield update
        await self.finished.wait()
        for update in self.after_finish:
            yield update


class StubTranscriber:
    def __init__(self, per_open: list[RecordingStream] | None = None, fail_to_open: bool = False) -> None:
        self.per_open = per_open or []
        self.fail_to_open = fail_to_open
        self.opened: list[int] = []

    def open(self, sample_rate: int, timeout: float, mode: RecognitionModeEnum):
        assert mode is RecognitionModeEnum.LIVE
        if self.fail_to_open:
            raise RuntimeError("yandex unavailable")
        self.opened.append(sample_rate)
        return self.per_open.pop(0) if self.per_open else RecordingStream()


async def eventually(condition) -> bool:
    for _ in range(100):
        if condition():
            return True
        await asyncio.sleep(0.01)
    return condition()


def transcriber_for(sink, streams, **kwargs) -> HandoverTranscriber:
    async def on_update(speaker: SpeakerEnum, stream_id: int, update: TranscriptUpdate) -> None:
        sink.append((speaker, update.text, update.is_final))

    return HandoverTranscriber(
        call_id="call-1",
        sample_rate=SAMPLE_RATE,
        on_update=on_update,
        transcriber=StubTranscriber(streams, **kwargs),
    )


async def test_each_leg_gets_its_own_stream_because_streaming_cannot_diarize():
    sink = []
    caller = RecordingStream([TranscriptUpdate("здравствуйте", True)])
    operator = RecordingStream([TranscriptUpdate("слушаю вас", True)])
    transcriber = transcriber_for(sink, [caller, operator])

    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    transcriber.feed(AudioSourceEnum.OPERATOR, FRAME)
    assert await eventually(lambda: len(sink) >= 2)
    await transcriber.aclose()

    assert caller.written == [FRAME]
    assert operator.written == [FRAME]
    assert (SpeakerEnum.CALLER, "здравствуйте", True) in sink
    assert (SpeakerEnum.OPERATOR, "слушаю вас", True) in sink


async def test_the_assistant_leg_is_never_transcribed():
    sink = []
    transcriber = transcriber_for(sink, [])

    transcriber.feed(AudioSourceEnum.ASSISTANT, FRAME)

    assert transcriber.legs == {}


async def test_a_stream_opens_only_when_its_leg_actually_speaks():
    sink = []
    transcriber = transcriber_for(sink, [])

    transcriber.feed(AudioSourceEnum.CALLER, FRAME)

    assert await eventually(lambda: transcriber.transcriber.opened == [SAMPLE_RATE])
    await transcriber.aclose()


async def test_empty_audio_opens_nothing():
    sink = []
    transcriber = transcriber_for(sink, [])

    transcriber.feed(AudioSourceEnum.CALLER, b"")

    assert transcriber.legs == {}


async def test_a_failure_to_open_never_reaches_the_bridge(monkeypatch):
    sink = []
    monkeypatch.setattr(handover_transcript, "CLOSE_TIMEOUT_SECONDS", 0.05)
    transcriber = transcriber_for(sink, [], fail_to_open=True)

    transcriber.feed(AudioSourceEnum.CALLER, FRAME)

    assert await eventually(lambda: transcriber.legs[AudioSourceEnum.CALLER].open_attempts >= 1)
    assert transcriber.transcriber.opened == []
    assert sink == []
    assert transcriber.billed_seconds() == 0
    await transcriber.aclose()


async def test_reopen_attempts_are_backed_off_not_per_frame(monkeypatch):
    sink = []
    monkeypatch.setattr(handover_transcript, "CLOSE_TIMEOUT_SECONDS", 0.05)
    transcriber = transcriber_for(sink, [], fail_to_open=True)

    for _ in range(20):
        transcriber.feed(AudioSourceEnum.CALLER, FRAME)
        await asyncio.sleep(0.005)

    assert transcriber.legs[AudioSourceEnum.CALLER].open_attempts == 1
    await transcriber.aclose()


async def test_a_stream_that_dies_mid_call_is_dropped_without_raising():
    sink = []
    dying = RecordingStream(fail_on_send=True)
    transcriber = transcriber_for(sink, [dying])

    transcriber.feed(AudioSourceEnum.CALLER, FRAME)

    assert await eventually(lambda: transcriber.legs[AudioSourceEnum.CALLER].stream is None)
    await transcriber.aclose()


async def test_a_dropped_stream_is_reopened_after_the_backoff(monkeypatch):
    sink = []
    monkeypatch.setattr(handover_transcript, "OPEN_RETRY_SECONDS", 0.0)
    dying = RecordingStream(fail_on_send=True)
    healthy = RecordingStream([TranscriptUpdate("снова здесь", True)])
    transcriber = transcriber_for(sink, [dying, healthy])

    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    assert await eventually(lambda: transcriber.legs[AudioSourceEnum.CALLER].stream is None)
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)

    assert await eventually(lambda: healthy.written == [FRAME])
    assert await eventually(lambda: (SpeakerEnum.CALLER, "снова здесь", True) in sink)
    await transcriber.aclose()


@pytest.mark.parametrize("reader_error", [False, True])
async def test_reader_only_completion_reopens_before_forwarding_new_speech(monkeypatch, reader_error):
    monkeypatch.setattr(handover_transcript, "OPEN_RETRY_SECONDS", 0.0)
    sink = []

    class EndedStream(RecordingStream):
        async def __aiter__(self):
            await self.finished.wait()
            if reader_error:
                raise RuntimeError("reader failed while the sender remained writable")
            for update in self.after_finish:
                yield update

    ended = EndedStream()
    healthy = RecordingStream([TranscriptUpdate("передаю новый номер", True)])
    transcriber = transcriber_for(sink, [ended, healthy])
    try:
        transcriber.feed(AudioSourceEnum.OPERATOR, FRAME)
        assert await eventually(lambda: ended.written == [FRAME])
        ended.finished.set()
        await asyncio.sleep(0)
        transcriber.feed(AudioSourceEnum.OPERATOR, FRAME)
        assert await eventually(lambda: healthy.written == [FRAME])
        assert ended.written == [FRAME]
        assert (SpeakerEnum.OPERATOR, "передаю новый номер", True) in sink
    finally:
        await transcriber.aclose()


@pytest.mark.parametrize("by_audio", [False, True])
async def test_planned_rotation_preserves_finals_and_reopens_without_failure_backoff(monkeypatch, by_audio):
    monkeypatch.setattr(handover_transcript, "STREAM_ROTATION_SECONDS", 0.1)
    sink = []
    first = RecordingStream(after_finish=[TranscriptUpdate("первая реплика", True)])
    second = RecordingStream([TranscriptUpdate("новая реплика", True)])
    transcriber = transcriber_for(sink, [first, second])
    try:
        transcriber.feed(AudioSourceEnum.CALLER, bytes(BYTES_PER_SECOND // (10 if by_audio else 100)))
        assert await eventually(first.finished.is_set)
        transcriber.feed(AudioSourceEnum.CALLER, FRAME)
        assert await eventually(lambda: second.written == [FRAME])
        assert (SpeakerEnum.CALLER, "первая реплика", True) in sink
        assert (SpeakerEnum.CALLER, "новая реплика", True) in sink
    finally:
        await transcriber.aclose()
    assert transcriber.billed_seconds() == 2 * STT_BILLING_BLOCK_SECONDS


async def test_reopened_streams_keep_their_individual_billing_minima(monkeypatch):
    monkeypatch.setattr(handover_transcript, "OPEN_RETRY_SECONDS", 0.0)
    first, second = RecordingStream(), RecordingStream()
    transcriber = transcriber_for([], [first, second])
    try:
        transcriber.feed(AudioSourceEnum.CALLER, bytes(BYTES_PER_SECOND))
        assert await eventually(lambda: len(first.written) == 1)
        first.fail_on_send = True
        transcriber.feed(AudioSourceEnum.CALLER, FRAME)
        assert await eventually(lambda: transcriber.legs[AudioSourceEnum.CALLER].stream is None)
        transcriber.feed(AudioSourceEnum.CALLER, bytes(BYTES_PER_SECOND))
        assert await eventually(lambda: len(second.written) == 1)
    finally:
        await transcriber.aclose()
    assert transcriber.billed_seconds() == 2 * STT_BILLING_BLOCK_SECONDS


async def test_a_final_still_in_flight_at_hangup_lands_before_close_returns():
    sink = []
    caller = RecordingStream(after_finish=[TranscriptUpdate("до свидания", True)])
    transcriber = transcriber_for(sink, [caller])
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    assert await eventually(lambda: caller.written == [FRAME])

    await transcriber.aclose()

    assert (SpeakerEnum.CALLER, "до свидания", True) in sink


async def test_audio_queued_at_close_is_sent_before_the_stream_finishes():
    sink = []
    caller = RecordingStream()
    transcriber = transcriber_for(sink, [caller])
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    assert await eventually(lambda: caller.written == [FRAME])
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)

    await transcriber.aclose()

    assert caller.written == [FRAME, FRAME, FRAME]
    assert caller.finished.is_set()


@pytest.mark.parametrize("source", [AudioSourceEnum.CALLER, AudioSourceEnum.OPERATOR])
@pytest.mark.parametrize("by_audio", [False, True])
@pytest.mark.parametrize("retirement_started", [False, True])
@pytest.mark.parametrize("failed_open", [False, True])
async def test_close_drains_admitted_audio_across_planned_rotation(
    monkeypatch,
    source,
    by_audio,
    retirement_started,
    failed_open,
):
    if by_audio:
        monkeypatch.setattr(handover_transcript, "STREAM_ROTATION_SECONDS", len(FRAME) / BYTES_PER_SECOND)
    sending = asyncio.Event()
    release_send = asyncio.Event()
    retiring = asyncio.Event()
    release_finish = asyncio.Event()
    tail = b"\x03\x04" * 320

    class RecognizedStream(RecordingStream):
        async def __aiter__(self):
            await self.finished.wait()
            for pcm in self.written:
                yield TranscriptUpdate("первая реплика" if pcm == FRAME else "последние слова", True)

    class PausedStream(RecognizedStream):
        async def send(self, pcm16):
            await super().send(pcm16)
            sending.set()
            await release_send.wait()

        async def finish(self):
            retiring.set()
            await release_finish.wait()
            await super().finish()

    first, second = PausedStream(), RecognizedStream()
    sink = []
    transcriber = transcriber_for(sink, [first, second])
    if failed_open:
        monkeypatch.setattr(handover_transcript, "OPEN_RETRY_SECONDS", 0.0)
        open_stream = transcriber.transcriber.open

        def fail_once(sample_rate, timeout, mode):
            monkeypatch.setattr(transcriber.transcriber, "open", open_stream)
            raise RuntimeError("initial recognition open failed")

        monkeypatch.setattr(transcriber.transcriber, "open", fail_once)
    closing = None
    try:
        transcriber.feed(source, FRAME)
        await asyncio.wait_for(sending.wait(), 1.0)
        leg = transcriber.legs[source]
        assert leg.open_attempts == (2 if failed_open else 1)
        if not by_audio:
            leg.rotate_at = asyncio.get_running_loop().time() - 1
        transcriber.feed(source, tail)
        if retirement_started:
            release_send.set()
            await asyncio.wait_for(retiring.wait(), 1.0)
        closing = asyncio.create_task(transcriber.aclose())
        assert await eventually(lambda: leg.closing)
        release_send.set()
        release_finish.set()
    finally:
        release_send.set()
        release_finish.set()
        if closing is not None:
            await closing
        else:
            await transcriber.aclose()

    assert first.written + second.written == [FRAME, tail]
    assert leg.queued_bytes == 0
    assert leg.open_attempts == (3 if failed_open else 2)
    speaker = handover_transcript.TRANSCRIBED_LEGS[source]
    assert sink == [(speaker, "первая реплика", True), (speaker, "последние слова", True)]
    assert transcriber.billed_seconds() == len(transcriber.transcriber.opened) * STT_BILLING_BLOCK_SECONDS


async def test_a_wedged_stream_cannot_hold_finalize_hostage(monkeypatch):
    sink = []
    monkeypatch.setattr(handover_transcript, "CLOSE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(handover_transcript, "FINAL_DRAIN_TIMEOUT_SECONDS", 0.05)
    wedged = RecordingStream(block_sends=True)
    transcriber = transcriber_for(sink, [wedged])
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    await asyncio.sleep(0.05)

    await asyncio.wait_for(transcriber.aclose(), timeout=2.0)

    leg = transcriber.legs[AudioSourceEnum.CALLER]
    assert leg.pump.done()
    assert leg.reader is None or leg.reader.done()


async def test_a_stalled_stream_sheds_oldest_audio_instead_of_backing_up():
    sink = []
    blocked = RecordingStream(block_sends=True)
    transcriber = transcriber_for(sink, [blocked])
    second = int(handover_transcript.MAX_QUEUED_SECONDS) * BYTES_PER_SECOND

    for _ in range(3):
        transcriber.feed(AudioSourceEnum.CALLER, b"\x00" * second)
    await asyncio.sleep(0.05)

    leg = transcriber.legs[AudioSourceEnum.CALLER]
    assert leg.queued_bytes <= handover_transcript.MAX_QUEUED_SECONDS * BYTES_PER_SECOND
    assert leg.overflow_warned
    await transcriber.aclose()


async def test_feeding_after_close_is_a_no_op():
    sink = []
    transcriber = transcriber_for(sink, [])
    await transcriber.aclose()

    transcriber.feed(AudioSourceEnum.CALLER, FRAME)

    assert transcriber.legs == {}


async def test_closing_twice_is_safe():
    sink = []
    transcriber = transcriber_for(sink, [])

    await transcriber.aclose()
    await transcriber.aclose()

    assert transcriber.closed


async def test_billed_seconds_rounds_each_leg_up_to_a_whole_block():
    sink = []
    transcriber = transcriber_for(sink, [RecordingStream(), RecordingStream()])
    one_second = b"\x00" * BYTES_PER_SECOND

    transcriber.feed(AudioSourceEnum.CALLER, one_second)
    for _ in range(16):
        transcriber.feed(AudioSourceEnum.OPERATOR, one_second)
        await asyncio.sleep(0)
    assert await eventually(lambda: sum(leg.sent_bytes for leg in transcriber.legs.values()) == 17 * BYTES_PER_SECOND)

    assert transcriber.billed_seconds() == STT_BILLING_BLOCK_SECONDS + 2 * STT_BILLING_BLOCK_SECONDS
    await transcriber.aclose()


async def test_an_opened_stream_bills_its_first_block_even_when_the_leg_stays_quiet():
    sink = []
    transcriber = transcriber_for(sink, [RecordingStream()])

    transcriber.feed(AudioSourceEnum.CALLER, b"\x00" * 320)
    assert await eventually(lambda: transcriber.legs[AudioSourceEnum.CALLER].ever_opened)

    assert transcriber.billed_seconds() == STT_BILLING_BLOCK_SECONDS
    await transcriber.aclose()


async def test_nothing_is_billed_when_no_leg_ever_spoke():
    sink = []
    transcriber = transcriber_for(sink, [])

    assert transcriber.billed_seconds() == 0


async def test_audio_that_never_reached_yandex_is_not_billed():
    sink = []
    dying = RecordingStream(fail_on_send=True)
    transcriber = transcriber_for(sink, [dying])

    transcriber.feed(AudioSourceEnum.CALLER, b"\x00" * BYTES_PER_SECOND)
    assert await eventually(lambda: transcriber.legs[AudioSourceEnum.CALLER].ever_opened)

    assert transcriber.billed_seconds() == STT_BILLING_BLOCK_SECONDS
    await transcriber.aclose()


async def test_two_wedged_legs_close_in_parallel_not_in_sequence(monkeypatch):
    sink = []
    monkeypatch.setattr(handover_transcript, "CLOSE_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(handover_transcript, "FINAL_DRAIN_TIMEOUT_SECONDS", 0.05)
    transcriber = transcriber_for(sink, [RecordingStream(block_sends=True), RecordingStream(block_sends=True)])
    transcriber.feed(AudioSourceEnum.CALLER, FRAME)
    transcriber.feed(AudioSourceEnum.OPERATOR, FRAME)
    await asyncio.sleep(0.05)

    start = asyncio.get_running_loop().time()
    await asyncio.wait_for(transcriber.aclose(), timeout=2.0)
    elapsed = asyncio.get_running_loop().time() - start

    assert elapsed < 0.55
    assert all(leg.pump.done() for leg in transcriber.legs.values())
