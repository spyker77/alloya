import array
from collections.abc import Awaitable, Callable

DEAD_AIR_CUE_TEXT = "Мм."
DEAD_AIR_CUE_MS = 350
BACKCHANNEL_TEXT = "Угу."
BACKCHANNEL_CUE_MS = 400
CUE_FADE_MS = 60
CUE_ONSET_RMS = 400.0
CUE_ONSET_WINDOW_MS = 10

_cache: dict[tuple, bytes] = {}


def _samples(pcm: bytes) -> array.array:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    return samples


def _rms(samples: array.array) -> float:
    return (sum(s * s for s in samples) / len(samples)) ** 0.5 if samples else 0.0


def onset_index(pcm: bytes, rate: int, floor: float = CUE_ONSET_RMS) -> int:
    samples = _samples(pcm)
    window = rate * CUE_ONSET_WINDOW_MS // 1000
    for start in range(0, len(samples) - window, window):
        if _rms(samples[start : start + window]) > floor:
            return start
    return 0


def trim_to_cue(pcm: bytes, rate: int, keep_ms: int, fade_ms: int = CUE_FADE_MS) -> bytes:
    samples = _samples(pcm)
    start = onset_index(pcm, rate)
    cut = array.array("h", samples[start : start + rate * keep_ms // 1000])
    fade = min(len(cut), rate * fade_ms // 1000)
    for i in range(len(cut) - fade, len(cut)):
        cut[i] = int(cut[i] * (len(cut) - 1 - i) / fade)
    return cut.tobytes()


async def spoken_cue(
    key: tuple,
    rate: int,
    text: str,
    keep_ms: int,
    synthesize: Callable[[str], Awaitable[bytes | None]],
) -> bytes | None:
    cached = _cache.get(key)
    if cached is not None:
        return cached
    spoken = await synthesize(text)
    if spoken is None:
        return None
    cue = trim_to_cue(spoken, rate, keep_ms)
    _cache[key] = cue
    return cue


async def dead_air_cue(key: tuple, rate: int, synthesize: Callable[[str], Awaitable[bytes | None]]) -> bytes | None:
    return await spoken_cue((DEAD_AIR_CUE_TEXT, *key), rate, DEAD_AIR_CUE_TEXT, DEAD_AIR_CUE_MS, synthesize)


async def backchannel_cue(key: tuple, rate: int, synthesize: Callable[[str], Awaitable[bytes | None]]) -> bytes | None:
    return await spoken_cue((BACKCHANNEL_TEXT, *key), rate, BACKCHANNEL_TEXT, BACKCHANNEL_CUE_MS, synthesize)
