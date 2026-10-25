import asyncio
import contextlib
import time
from collections import deque
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
import websockets

from tests.manual._web_call import audio_frame
from tests.manual.noise_bank._mixer import FRAME_MS, FRAME_SAMPLES, LINE_GAIN, RATE, Bed, float_to_pcm


class MarkKindEnum(StrEnum):
    SAY = "say"
    OVERLAY = "overlay"


@dataclass
class Mark:
    kind: MarkKindEnum
    label: str
    start: float | None
    end: float | None
    speech_end: float | None


@dataclass
class Playing:
    samples: np.ndarray
    cursor: int
    mark: Mark
    done: asyncio.Event
    speech_end_offset: float


class NoisyLine:
    def __init__(self, call, bed: Bed) -> None:
        self.call = call
        self.bed = bed
        self.marks: list[Mark] = []
        self.clipped_samples = 0
        self.frames_sent = 0
        self._speech: deque[Playing] = deque()
        self._overlays: list[Playing] = []
        self._task: asyncio.Task | None = None
        self.closed = asyncio.Event()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._pump())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def say(self, samples: np.ndarray, label: str, speech_end_offset: float) -> Mark:
        mark = Mark(MarkKindEnum.SAY, label, None, None, None)
        playing = Playing(samples.astype(np.float32), 0, mark, asyncio.Event(), speech_end_offset)
        self.marks.append(mark)
        self._speech.append(playing)
        await playing.done.wait()
        return mark

    def overlay(self, samples: np.ndarray, label: str, speech_end_offset: float) -> Mark:
        mark = Mark(MarkKindEnum.OVERLAY, label, None, None, None)
        self.marks.append(mark)
        self._overlays.append(Playing(samples.astype(np.float32), 0, mark, asyncio.Event(), speech_end_offset))
        return mark

    async def quiet(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self.closed.wait()

    def _take(self, playing: Playing, now: float) -> np.ndarray:
        if playing.mark.start is None:
            playing.mark.start = now
        speech_remaining = playing.speech_end_offset - playing.cursor / RATE
        if playing.mark.speech_end is None or speech_remaining > 0:
            playing.mark.speech_end = now + speech_remaining
        chunk = playing.samples[playing.cursor : playing.cursor + FRAME_SAMPLES]
        playing.cursor += FRAME_SAMPLES
        if playing.cursor >= len(playing.samples):
            playing.mark.end = now + len(chunk) / FRAME_SAMPLES * FRAME_MS / 1000
            playing.done.set()
        if len(chunk) < FRAME_SAMPLES:
            chunk = np.pad(chunk, (0, FRAME_SAMPLES - len(chunk)))
        return chunk

    def compose(self, now: float) -> np.ndarray:
        frame = self.bed.next_frame().astype(np.float32).copy()
        if self._speech:
            frame += self._take(self._speech[0], now)
            if self._speech[0].done.is_set():
                self._speech.popleft()
        for playing in list(self._overlays):
            frame += self._take(playing, now)
            if playing.done.is_set():
                self._overlays.remove(playing)
        frame *= LINE_GAIN
        self.clipped_samples += int(np.count_nonzero(np.abs(frame) > 1.0))
        return frame

    async def _pump(self) -> None:
        started = time.monotonic()
        try:
            while not (self.call.ended or self.call.closed):
                now = time.monotonic()
                try:
                    await self.call.send(audio_frame(float_to_pcm(self.compose(now))))
                except websockets.ConnectionClosed:
                    break
                self.frames_sent += 1
                deadline = started + self.frames_sent * FRAME_MS / 1000
                await asyncio.sleep(max(0.0, deadline - time.monotonic()))
        finally:
            self.closed.set()
            for playing in [*self._speech, *self._overlays]:
                playing.done.set()
