import asyncio
import base64
import json
import time
import wave

import numpy as np
import pytest
import websockets

from tests.manual.noise_bank import _mixer as mixer
from tests.manual.noise_bank._line import MarkKindEnum, NoisyLine


def tone(seconds: float, level: float) -> np.ndarray:
    t = np.arange(int(mixer.RATE * seconds)) / mixer.RATE
    return (level * np.sqrt(2) * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def noise(seconds: float, seed: int) -> np.ndarray:
    return (0.1 * np.random.default_rng(seed).standard_normal(int(mixer.RATE * seconds))).astype(np.float32)


def test_pcm_round_trip_is_exact_for_integer_levels():
    samples = np.array([0.0, 0.5, -0.5, 0.999], dtype=np.float32)

    back = mixer.pcm_to_float(mixer.float_to_pcm(samples))

    assert np.allclose(back, samples, atol=1 / 32768)


def test_active_rms_ignores_the_silence_around_speech():
    speech = tone(1.0, 0.1)
    padded = np.concatenate((np.zeros(mixer.RATE), speech, np.zeros(mixer.RATE))).astype(np.float32)

    assert abs(mixer.active_rms(padded) - mixer.active_rms(speech)) < 0.01
    assert mixer.active_rms(np.zeros(100, dtype=np.float32)) == 0.0


def test_scaling_reaches_the_requested_active_level():
    assert abs(mixer.active_rms(mixer.scaled(tone(0.5, 0.3), 0.05)) - 0.05) < 0.002


def test_the_bed_is_scaled_to_the_signal_to_noise_ratio_over_the_caller_level():
    scene = noise(20.0, 1)
    caller_rms = 0.1

    bed = mixer.build_bed(scene, caller_rms, 10.0, 5.0, "k", mixer.CodecEnum.WIDEBAND)

    level = float(np.sqrt(np.mean(bed.samples.astype(np.float64) ** 2)))
    assert abs(20 * np.log10(caller_rms / level) - 10.0) < 0.5
    assert len(bed.samples) == 5 * mixer.RATE


def test_the_bed_offset_is_deterministic_per_key_and_differs_across_keys():
    scene = noise(30.0, 2)
    first = mixer.build_bed(scene, 0.1, 0.0, 2.0, "a", mixer.CodecEnum.WIDEBAND)
    again = mixer.build_bed(scene, 0.1, 0.0, 2.0, "a", mixer.CodecEnum.WIDEBAND)
    other = mixer.build_bed(scene, 0.1, 0.0, 2.0, "b", mixer.CodecEnum.WIDEBAND)

    assert np.array_equal(first.samples, again.samples)
    assert not np.array_equal(first.samples, other.samples)


def test_the_bed_loops_seamlessly_in_frames():
    bed = mixer.Bed(np.arange(1.5 * mixer.FRAME_SAMPLES, dtype=np.float32), 0)

    frames = [bed.next_frame() for _ in range(3)]

    assert all(len(frame) == mixer.FRAME_SAMPLES for frame in frames)
    assert frames[0][0] == 0.0
    assert frames[1][0] == mixer.FRAME_SAMPLES
    assert frames[1][mixer.FRAME_SAMPLES // 2] == 0.0
    assert mixer.silent_bed().next_frame().tolist() == [0.0] * mixer.FRAME_SAMPLES


def test_the_g711_round_trip_keeps_length_and_band_limits_the_signal():
    clip = tone(0.5, 0.1)
    high = (0.1 * np.sqrt(2) * np.sin(2 * np.pi * 7000 * np.arange(len(clip)) / mixer.RATE)).astype(np.float32)

    out = mixer.g711_round_trip(clip)
    filtered = mixer.g711_round_trip(high)

    assert len(out) == len(clip)
    assert abs(mixer.active_rms(out) - mixer.active_rms(clip)) < 0.01
    assert mixer.active_rms(filtered) < 0.02
    assert np.array_equal(mixer.through_codec(clip, mixer.CodecEnum.WIDEBAND), clip)


def test_trimming_fades_the_tail_and_speech_end_follows_the_last_active_sample():
    clip = tone(2.0, 0.1)

    short = mixer.trimmed(clip, 1.0)

    assert len(short) == mixer.RATE
    assert abs(short[-1]) < 1e-3
    assert abs(mixer.speech_end_seconds(np.concatenate((short, np.zeros(mixer.RATE)))) - 1.0) < 0.01


def test_a_prepared_utterance_sits_at_the_requested_level_below_the_caller():
    prepared = mixer.prepare_utterance(tone(1.0, 0.3), 0.1, -6.0, mixer.CodecEnum.WIDEBAND)

    assert abs(20 * np.log10(mixer.active_rms(prepared) / 0.1) + 6.0) < 0.3


def test_deterministic_offsets_stay_inside_the_span():
    assert mixer.deterministic_offset("x", 0) == 0
    assert 0 <= mixer.deterministic_offset("x", 1000) < 1000
    assert mixer.deterministic_offset("x", 1000) == mixer.deterministic_offset("x", 1000)


def test_reader_loading_reads_the_selection_text(tmp_path):
    samples = tone(0.2, 0.1)
    with wave.open(str(tmp_path / "human-7-1.wav"), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(mixer.SOURCE_RATE)
        stream.writeframes(mixer.float_to_pcm(samples[: int(mixer.SOURCE_RATE * 0.2)]))
    (tmp_path / "human-selection.json").write_text(
        json.dumps({"speakers": [{"speaker": 7, "clips": [{"text": "a"}, {"text": "второй клип"}]}]})
    )

    utterance = mixer.load_reader(tmp_path, "7", 1)

    assert utterance.text == "второй клип"
    assert abs(len(utterance.samples) / mixer.RATE - 0.2) < 0.01
    assert len(utterance.sha256) == 64


class FakeCall:
    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.ended = False
        self.closed = False
        self.error: str | None = None

    async def send(self, frame: dict) -> None:
        self.frames.append(base64.b64decode(frame["audio"]))


class ClosingCall(FakeCall):
    def __init__(self, frames_before_close: int) -> None:
        super().__init__()
        self.frames_before_close = frames_before_close

    async def send(self, frame: dict) -> None:
        if len(self.frames) >= self.frames_before_close:
            self.closed = True
            self.error = "connection closed: received 1000 (OK)"
            raise websockets.exceptions.ConnectionClosedOK(None, None)
        await super().send(frame)


async def _drive(line: NoisyLine, seconds: float) -> None:
    await line.start()
    await asyncio.sleep(seconds)
    await line.stop()


async def test_the_line_mixes_frames_in_order_and_tracks_speech_end_through_stalls():
    speech = np.zeros(4 * mixer.FRAME_SAMPLES, dtype=np.float32)
    speech[: mixer.RATE // 10] = 0.2
    bystander = np.zeros_like(speech)
    bystander[: 2 * mixer.FRAME_SAMPLES] = 0.05

    for clocks, speech_ends, overlay_ends in (
        ((10.0, 10.04, 10.08, 10.12), (10.1, 10.1, 10.1, 10.1), (10.08, 10.08, 10.08, 10.08)),
        ((10.0, 10.44, 10.88, 11.92), (10.1, 10.5, 10.9, 10.9), (10.08, 10.48, 10.48, 10.48)),
    ):
        bed = mixer.Bed(np.full(mixer.RATE, 0.01, dtype=np.float32), 0)
        line = NoisyLine(FakeCall(), bed)
        overlay = line.overlay(bystander, "bystander", mixer.speech_end_seconds(bystander))
        saying = asyncio.create_task(line.say(speech, "caller", mixer.speech_end_seconds(speech)))
        try:
            await asyncio.sleep(0)
            mark = line.marks[-1]
            frames = []
            for now, speech_end, overlay_end in zip(clocks, speech_ends, overlay_ends, strict=True):
                frames.append(line.compose(now))
                assert mark.start == overlay.start == 10.0
                assert mark.speech_end == pytest.approx(speech_end)
                assert overlay.speech_end == pytest.approx(overlay_end)
            assert await saying is mark
        finally:
            saying.cancel()
            await asyncio.gather(saying, return_exceptions=True)

        assert mark.kind is MarkKindEnum.SAY and overlay.kind is MarkKindEnum.OVERLAY
        assert mark.end == overlay.end == pytest.approx(clocks[-1] + 0.04)
        np.testing.assert_allclose(np.concatenate(frames), mixer.LINE_GAIN * (0.01 + speech + bystander))
        assert line.clipped_samples == 0
        assert [m.label for m in line.marks] == ["bystander", "caller"]
        np.testing.assert_allclose(line.compose(20.0), mixer.LINE_GAIN * 0.01)
        assert mark.start == overlay.start == 10.0
        assert mark.speech_end == pytest.approx(speech_ends[-1])
        assert overlay.speech_end == pytest.approx(overlay_ends[-1])


async def test_the_line_counts_clipped_samples_and_stops_with_the_call():
    call = FakeCall()
    line = NoisyLine(call, mixer.silent_bed())
    await line.start()
    try:
        await line.say(np.full(mixer.FRAME_SAMPLES, 2.0, dtype=np.float32), "loud", 0.04)
    finally:
        await line.stop()

    assert line.clipped_samples == mixer.FRAME_SAMPLES
    call.ended = True
    await _drive(line, 0.1)
    assert line.frames_sent == len(call.frames)


async def test_a_closed_socket_releases_the_speaker_and_ends_the_quiet_early():
    call = ClosingCall(2)
    line = NoisyLine(call, mixer.silent_bed())
    await line.start()
    try:
        async with asyncio.timeout(2.0):
            mark = await line.say(np.full(5 * mixer.FRAME_SAMPLES, 0.2, dtype=np.float32), "caller", 0.1)
        started = time.monotonic()
        await line.quiet(5.0)
    finally:
        await line.stop()

    assert line.closed.is_set()
    assert mark.start is not None and mark.end is None
    assert len(call.frames) == 2 and line.frames_sent == 2
    assert time.monotonic() - started < 1.0
