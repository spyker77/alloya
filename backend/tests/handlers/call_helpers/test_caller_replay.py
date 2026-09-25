from src.handlers.call_helpers.caller_replay import CallerReplay, ReplaySegment

RATE = 8000


def frames(count: int, tag: int) -> tuple[bytes, ...]:
    return tuple(bytes([tag, index]) * 160 for index in range(count))


def test_speech_not_yet_committed_replays_without_a_commit():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(3, 1), RATE)

    assert replay.segments() == [ReplaySegment(frames(3, 1), RATE, False)]


def test_every_unsettled_commit_replays_with_its_own_audio_and_the_speech_after_it():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE)
    replay.committed()
    replay.forwarded(frames(2, 2), RATE)
    replay.committed()
    replay.forwarded(frames(1, 3), RATE)

    assert replay.segments() == [
        ReplaySegment(frames(2, 1), RATE, True),
        ReplaySegment(frames(2, 2), RATE, True),
        ReplaySegment(frames(1, 3), RATE, False),
    ]


def test_settling_forgets_every_committed_frame_and_keeps_the_speech_after_the_last_commit():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE)
    replay.committed()
    replay.forwarded(frames(2, 2), RATE)

    replay.settled()

    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, False)]
    assert replay.buffered_seconds() == 2 * len(frames(1, 2)[0]) / 2 / RATE


def test_a_commit_with_nothing_new_since_the_last_one_replays_once():
    replay = CallerReplay(max_seconds=30.0)
    replay.committed()
    replay.forwarded(frames(1, 1), RATE)
    replay.committed()
    replay.committed()

    assert replay.segments() == [ReplaySegment(frames(1, 1), RATE, True)]


def test_the_oldest_audio_is_dropped_beyond_the_cap_and_its_commit_with_it():
    replay = CallerReplay(max_seconds=0.05)
    replay.forwarded(frames(2, 1), RATE)
    replay.committed()
    replay.forwarded(frames(3, 2), RATE)

    assert replay.segments() == [ReplaySegment(frames(3, 2)[1:], RATE, False)]
