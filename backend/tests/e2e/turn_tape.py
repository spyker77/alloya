import array
import asyncio
import math
import time

from tests.e2e.audio import SAMPLE_RATE, VOICE_TONE_GAIN

AUDIBLE_RMS = 500.0
MARKER_RMS_FLOOR = AUDIBLE_RMS * VOICE_TONE_GAIN / math.hypot(1, VOICE_TONE_GAIN)
RUN_GAP_S = 0.25


def tone_levels(heard: list[tuple[float, bytes]], hz: int) -> list[tuple[float, float]]:
    coefficient = 2 * math.cos(2 * math.pi * hz / SAMPLE_RATE)
    levels = []
    for at, pcm in heard:
        samples = array.array("h")
        samples.frombytes(pcm)
        previous = before = 0.0
        for sample in samples:
            current = sample + coefficient * previous - before
            before, previous = previous, current
        power = previous**2 + before**2 - coefficient * previous * before
        level = math.sqrt(2 * max(power, 0.0)) / len(samples) if samples else 0.0
        levels.append((at, level))
    return levels


def audio_runs(
    heard: list[tuple[float, float]],
    floor: float = AUDIBLE_RMS,
    gap_s: float = RUN_GAP_S,
) -> list[tuple[float, float]]:
    runs: list[tuple[float, float]] = []
    start: float | None = None
    last: float | None = None
    for t, level in sorted(heard):
        if level < floor:
            continue
        if start is None or (last is not None and t - last > gap_s):
            if start is not None and last is not None:
                runs.append((start, last))
            start = t
        last = t
    if start is not None and last is not None:
        runs.append((start, last))
    return runs


def longest_run_from(heard: list[tuple[float, float]], since: float) -> float:
    lengths = [end - start for start, end in audio_runs(heard) if start >= since]
    return max(lengths, default=0.0)


def first_audible_at(heard: list[tuple[float, float]], since: float, floor: float = AUDIBLE_RMS) -> float | None:
    return next((t for t, level in sorted(heard) if t >= since and level >= floor), None)


async def line_settled(line, since: float, quiet_for_s: float = 1.5, timeout_s: float = 10.0) -> float:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        now = time.monotonic()
        audible = [t for t, level in line.heard if level >= AUDIBLE_RMS and t >= since]
        if audible and now - max(audible) >= quiet_for_s:
            return now
        await asyncio.sleep(0.1)
    raise AssertionError(f"the answer audio never settled: {line.describe()}")
