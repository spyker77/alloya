import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable

from src.ai.models import stt_billed_seconds
from src.enums.telephony import AudioSourceEnum, SpeakerEnum
from src.infrastructure.transcription import (
    STT_STREAM_TIMEOUT_SECONDS,
    RecognitionModeEnum,
    SpeechTranscriber,
    TranscriptionStream,
    TranscriptUpdate,
)

logger = logging.getLogger(__name__)

TRANSCRIBED_LEGS: dict[AudioSourceEnum, SpeakerEnum] = {
    AudioSourceEnum.CALLER: SpeakerEnum.CALLER,
    AudioSourceEnum.OPERATOR: SpeakerEnum.OPERATOR,
}

PCM16_BYTES_PER_SAMPLE = 2

MAX_QUEUED_SECONDS = 5
OPEN_RETRY_SECONDS = 5.0
FINAL_DRAIN_TIMEOUT_SECONDS = 2.0
CLOSE_TIMEOUT_SECONDS = 5.0
STREAM_ROTATION_SECONDS = 180.0
TranscriptSink = Callable[[SpeakerEnum, int, TranscriptUpdate], Awaitable[None]]


class TranscribedLeg:
    def __init__(
        self,
        call_id: str,
        speaker: SpeakerEnum,
        sample_rate: int,
        transcriber: SpeechTranscriber,
        on_update: TranscriptSink,
    ) -> None:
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
        self.stream_sent_bytes = 0
        self.retired_billed_seconds = 0
        self.rotate_at = 0.0
        self.retry_at = 0.0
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
        active = stt_billed_seconds(self.stream_sent_bytes / self.bytes_per_second) if self.stream is not None else 0
        return self.retired_billed_seconds + active

    async def _pump(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                reader_ended = self.reader is not None and self.reader.done()
                if self.stream is not None and (
                    reader_ended
                    or loop.time() >= self.rotate_at
                    or self.stream_sent_bytes >= STREAM_ROTATION_SECONDS * self.bytes_per_second
                ):
                    await self._retire_stream()
                    if reader_ended:
                        self.retry_at = loop.time() + OPEN_RETRY_SECONDS
                if not self.queue:
                    if self.closing:
                        break
                    self.wake.clear()
                    try:
                        async with asyncio.timeout(max(0.0, self.rotate_at - loop.time()) if self.stream else None):
                            await self.wake.wait()
                    except TimeoutError:
                        pass
                    continue
                if self.stream is None:
                    if self.closing and self.retry_at:
                        break
                    await asyncio.sleep(max(0.0, self.retry_at - loop.time()))
                    if self.closing and self.retry_at:
                        break
                    if not self._open():
                        self.retry_at = loop.time() + OPEN_RETRY_SECONDS
                        continue
                chunk = self.queue.popleft()
                self.queued_bytes -= len(chunk)
                try:
                    await self.stream.send(chunk)
                    self.sent_bytes += len(chunk)
                    self.stream_sent_bytes += len(chunk)
                except Exception:
                    logger.warning(
                        f"Call {self.call_id} - {self.speaker.value} transcription stream dropped", exc_info=True
                    )
                    await self._retire_stream()
                    self.retry_at = loop.time() + OPEN_RETRY_SECONDS
        finally:
            await self._retire_stream()

    def _open(self) -> bool:
        self.open_attempts += 1
        try:
            self.stream = self.transcriber.open(self.sample_rate, STT_STREAM_TIMEOUT_SECONDS, RecognitionModeEnum.LIVE)
        except Exception:
            logger.warning(f"Call {self.call_id} - could not open {self.speaker.value} transcription", exc_info=True)
            return False
        self.ever_opened = True
        self.retry_at = 0.0
        self.stream_sent_bytes = 0
        self.rotate_at = asyncio.get_running_loop().time() + STREAM_ROTATION_SECONDS
        self.reader = asyncio.create_task(self._read(self.stream, self.open_attempts))
        logger.info(f"Call {self.call_id} - transcribing the {self.speaker.value} leg")
        return True

    async def _read(self, stream: TranscriptionStream, stream_id: int) -> None:
        try:
            async for update in stream:
                await self.on_update(self.speaker, stream_id, update)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(f"Call {self.call_id} - {self.speaker.value} transcription ended early", exc_info=True)
        finally:
            self.wake.set()

    async def _retire_stream(self) -> None:
        stream, self.stream = self.stream, None
        reader, self.reader = self.reader, None
        if stream is not None:
            self.retired_billed_seconds += stt_billed_seconds(self.stream_sent_bytes / self.bytes_per_second)
        try:
            async with asyncio.timeout(FINAL_DRAIN_TIMEOUT_SECONDS):
                if stream is not None:
                    with contextlib.suppress(Exception):
                        await stream.finish()
                if reader is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.shield(reader)
        except TimeoutError:
            pass
        finally:
            if reader is not None and not reader.done():
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await reader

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
    def __init__(
        self,
        call_id: str,
        sample_rate: int,
        on_update: TranscriptSink,
        transcriber: SpeechTranscriber,
    ) -> None:
        self.call_id = call_id
        self.sample_rate = sample_rate
        self.on_update = on_update
        self.transcriber = transcriber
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
