import asyncio
import contextlib
import logging
import math
from collections import deque

from src.enums.telephony import AudioSourceEnum, SpeakerEnum
from src.infrastructure.transcription import (
    STT_STREAM_TIMEOUT_SECONDS,
    SpeechTranscriber,
    TranscriptionStream,
    get_speech_transcriber,
)

logger = logging.getLogger(__name__)

TRANSCRIBED_LEGS: dict[AudioSourceEnum, SpeakerEnum] = {
    AudioSourceEnum.CALLER: SpeakerEnum.CALLER,
    AudioSourceEnum.OPERATOR: SpeakerEnum.OPERATOR,
}

BILLING_BLOCK_SECONDS = 15
PCM16_BYTES_PER_SAMPLE = 2

MAX_QUEUED_SECONDS = 5
OPEN_RETRY_SECONDS = 5.0
FINAL_DRAIN_TIMEOUT_SECONDS = 2.0
CLOSE_TIMEOUT_SECONDS = 5.0


class TranscribedLeg:
    def __init__(self, call_id: str, speaker: SpeakerEnum, sample_rate: int, transcriber, on_update) -> None:
        self.call_id = call_id
        self.speaker = speaker
        self.sample_rate = sample_rate
        self.transcriber = transcriber
        self.on_update = on_update
        self.bytes_per_second = sample_rate * PCM16_BYTES_PER_SAMPLE
        self.queue: deque[bytes] = deque()
        self.queued_bytes = 0
        self.wake = asyncio.Event()
        self.sent_bytes = 0
        self.open_attempts = 0
        self.ever_opened = False
        self.overflow_warned = False
        self.closing = False
        self.stream: TranscriptionStream | None = None
        self.reader: asyncio.Task | None = None
        self.pump = asyncio.create_task(self._pump(), name=f"transcribe-{speaker.value}-{call_id}")

    def enqueue(self, pcm16: bytes) -> None:
        self.queue.append(pcm16)
        self.queued_bytes += len(pcm16)
        while self.queued_bytes > MAX_QUEUED_SECONDS * self.bytes_per_second:
            self.queued_bytes -= len(self.queue.popleft())
            if not self.overflow_warned:
                self.overflow_warned = True
                logger.warning(
                    f"Call {self.call_id} - {self.speaker.value} transcription lagging, dropping oldest audio"
                )
        self.wake.set()

    def billed_seconds(self) -> float:
        if not self.ever_opened:
            return 0.0
        return (
            max(1, math.ceil(self.sent_bytes / self.bytes_per_second / BILLING_BLOCK_SECONDS)) * BILLING_BLOCK_SECONDS
        )

    async def _pump(self) -> None:
        while True:
            if not self.queue:
                if self.closing:
                    break
                self.wake.clear()
                await self.wake.wait()
                continue
            if self.stream is None:
                if self.closing:
                    break
                if self.open_attempts:
                    await asyncio.sleep(OPEN_RETRY_SECONDS)
                    if self.closing:
                        break
                if not self._open():
                    if self.closing:
                        break
                    continue
            chunk = self.queue.popleft()
            self.queued_bytes -= len(chunk)
            try:
                await self.stream.send(chunk)
                self.sent_bytes += len(chunk)
            except Exception:
                logger.warning(
                    f"Call {self.call_id} - {self.speaker.value} transcription stream dropped", exc_info=True
                )
                await self._retire_stream()
        await self._retire_stream()

    def _open(self) -> bool:
        self.open_attempts += 1
        try:
            self.stream = self.transcriber.open(self.sample_rate, STT_STREAM_TIMEOUT_SECONDS)
        except Exception:
            logger.warning(f"Call {self.call_id} - could not open {self.speaker.value} transcription", exc_info=True)
            return False
        self.ever_opened = True
        self.reader = asyncio.create_task(self._read(self.stream))
        logger.info(f"Call {self.call_id} - transcribing the {self.speaker.value} leg")
        return True

    async def _read(self, stream: TranscriptionStream) -> None:
        try:
            async for update in stream:
                await self.on_update(self.speaker, update)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(f"Call {self.call_id} - {self.speaker.value} transcription ended early", exc_info=True)

    async def _retire_stream(self) -> None:
        if self.stream is not None:
            with contextlib.suppress(Exception):
                await self.stream.finish()
        reader = self.reader
        if reader is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(reader), FINAL_DRAIN_TIMEOUT_SECONDS)
            if not reader.done():
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await reader
        self.stream = None
        self.reader = None

    async def aclose(self) -> None:
        self.closing = True
        self.wake.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(self.pump), CLOSE_TIMEOUT_SECONDS)
        if not self.pump.done():
            self.pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.pump
        if self.reader is not None and not self.reader.done():
            self.reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.reader


class HandoverTranscriber:
    def __init__(self, call_id: str, sample_rate: int, on_update, transcriber: SpeechTranscriber | None = None) -> None:
        self.call_id = call_id
        self.sample_rate = sample_rate
        self.on_update = on_update
        self.transcriber = transcriber or get_speech_transcriber()
        self.legs: dict[AudioSourceEnum, TranscribedLeg] = {}
        self.closed = False

    def feed(self, source: AudioSourceEnum, pcm16: bytes) -> None:
        speaker = TRANSCRIBED_LEGS.get(source)
        if speaker is None or self.closed or not pcm16:
            return
        leg = self.legs.get(source)
        if leg is None:
            leg = TranscribedLeg(self.call_id, speaker, self.sample_rate, self.transcriber, self.on_update)
            self.legs[source] = leg
        leg.enqueue(pcm16)

    def billed_seconds(self) -> float:
        return sum(leg.billed_seconds() for leg in self.legs.values())

    async def aclose(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.legs:
            await asyncio.gather(*(leg.aclose() for leg in self.legs.values()))
