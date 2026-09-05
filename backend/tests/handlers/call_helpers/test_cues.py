import array
import math
from unittest.mock import AsyncMock

import src.handlers.call_helpers.cues as cues
from src.handlers.call_helpers.cues import CUE_FADE_MS, DEAD_AIR_CUE_MS, dead_air_cue, onset_index, trim_to_cue

RATE = 8000


def _tone(ms: int, amplitude: int = 6000) -> bytes:
    return array.array(
        "h", (int(amplitude * math.sin(2 * math.pi * 220 * i / RATE)) for i in range(RATE * ms // 1000))
    ).tobytes()


def _silence(ms: int) -> bytes:
    return b"\x00" * (RATE * ms // 1000 * 2)


def test_the_onset_skips_the_leading_silence_the_synthesizer_adds():
    assert onset_index(_silence(220) + _tone(500), RATE) == RATE * 220 // 1000


def test_a_cue_is_cut_to_human_length_from_the_onset_and_fades_out():
    cue = trim_to_cue(_silence(220) + _tone(1000), RATE, DEAD_AIR_CUE_MS)
    samples = array.array("h")
    samples.frombytes(cue)

    assert len(samples) == RATE * DEAD_AIR_CUE_MS // 1000
    assert samples[-1] == 0
    head = samples[: RATE * 10 // 1000]
    loud = samples[: len(samples) - RATE * CUE_FADE_MS // 1000]
    assert max(abs(s) for s in head) > 3000
    assert max(abs(s) for s in loud) > 5000


def test_a_clip_shorter_than_the_cue_is_returned_whole_without_an_index_error():
    cue = trim_to_cue(_tone(120), RATE, DEAD_AIR_CUE_MS)

    assert len(cue) == RATE * 120 // 1000 * 2


async def test_the_cue_is_synthesized_once_per_voice_and_then_served_from_memory(monkeypatch):
    synth = AsyncMock(return_value=_silence(220) + _tone(1000))
    monkeypatch.setattr(cues, "_cache", {})

    first = await dead_air_cue(("marina", "friendly", RATE), RATE, synth)
    second = await dead_air_cue(("marina", "friendly", RATE), RATE, synth)
    other = await dead_air_cue(("filipp", "neutral", RATE), RATE, synth)

    assert first == second
    assert synth.await_count == 2
    assert synth.await_args.args == ("Мм.",)
    assert other is not None and len(other) == len(first)


async def test_a_synthesis_that_returns_nothing_yields_no_cue_and_caches_nothing(monkeypatch):
    monkeypatch.setattr(cues, "_cache", {})

    assert await dead_air_cue(("marina", "friendly", RATE), RATE, AsyncMock(return_value=None)) is None
    assert cues._cache == {}
