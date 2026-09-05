from tests.e2e.audio import attenuate, mix, rms, speech_like_pcm
from tests.e2e.turn_tape import AUDIBLE_RMS, audio_runs, first_audible_at, longest_run_from


def _frames(start: float, seconds: float, level: float, step: float = 0.02) -> list[tuple[float, float]]:
    return [(start + i * step, level) for i in range(int(seconds / step))]


def test_a_clip_that_plays_to_the_end_is_one_long_run():
    heard = _frames(0.0, 3.0, 0.0) + _frames(3.0, 12.0, 3000.0) + _frames(15.0, 2.0, 0.0)

    assert [(round(s, 2), round(e, 2)) for s, e in audio_runs(heard)] == [(3.0, 14.98)]
    assert longest_run_from(heard, since=2.0) > 11.9
    assert first_audible_at(heard, since=0.0) == 3.0


def test_a_clip_cut_at_700_ms_is_a_short_run_followed_by_silence():
    heard = _frames(3.0, 0.7, 3000.0) + _frames(3.7, 11.3, 0.0)

    assert longest_run_from(heard, since=2.0) < 0.8


def test_a_brief_dropout_inside_a_clip_does_not_split_the_run():
    heard = _frames(3.0, 5.0, 3000.0) + _frames(8.0, 0.2, 0.0) + _frames(8.2, 5.0, 3000.0)

    assert len(audio_runs(heard)) == 1
    assert longest_run_from(heard, since=0.0) > 10.0


def test_runs_before_the_window_are_ignored():
    heard = _frames(0.0, 4.0, 3000.0) + _frames(4.0, 6.0, 0.0) + _frames(10.0, 1.0, 3000.0)

    assert round(longest_run_from(heard, since=9.0), 1) == 1.0


def test_the_synthetic_voice_is_audible_and_silence_is_not():
    assert rms(speech_like_pcm(200)) > AUDIBLE_RMS
    assert rms(b"\x00" * 320) == 0.0


def test_echo_arithmetic_keeps_the_signal_inside_int16():
    loud = speech_like_pcm(40)

    assert rms(attenuate(loud, 0.5)) < rms(loud)
    assert len(mix(loud, attenuate(loud, 0.5))) == len(loud)
    assert rms(mix(loud, loud)) >= rms(loud)
