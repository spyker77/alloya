from src.handlers.call_helpers.audio_clock import AudioClock


def test_buffer_ms_converts_to_a_real_timestamp():
    clock = AudioClock()
    clock.on_append(1000.0)  # first frame of the window went out at t=1000
    clock.on_append(1000.02)  # later frames must not re-anchor
    assert clock.at(0) == 1000.0
    assert clock.at(1520) == 1001.52  # the caller stopped talking 1.52s into this window


def test_unanchored_window_returns_none_rather_than_guessing():
    clock = AudioClock()
    assert clock.at(1520) is None  # nothing appended yet — a timestamp here would be invented
    assert clock.elapsed_since(1520) is None


def test_commit_drops_the_anchor_because_the_provider_counter_restarts():
    clock = AudioClock()
    clock.on_append(1000.0)
    assert clock.at(1520) == 1001.52

    clock.on_commit()
    assert clock.at(520) is None  # stale anchor refused

    clock.on_append(1010.0)  # the next window's first frame
    assert clock.at(520) == 1010.52


def test_a_negative_offset_is_refused():
    clock = AudioClock()
    clock.on_append(1000.0)
    assert clock.at(-1) is None


def test_the_measured_gap_is_the_silence_window_not_a_constant():
    clock = AudioClock()
    clock.on_append(100.0)
    eou_at = clock.at(1520)  # caller's last word, per the provider
    speech_stopped_at = 101.52 + 0.94  # VAD reported end-of-turn 940ms later on this turn
    assert eou_at is not None
    assert round((speech_stopped_at - eou_at) * 1000) == 940
