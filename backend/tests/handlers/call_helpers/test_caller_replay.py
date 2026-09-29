from itertools import product

import pytest

from src.handlers.call_helpers.caller_replay import CallerReplay, ReplaySegment, ReplaySettlement

RATE = 8000


def frames(count: int, tag: int) -> tuple[bytes, ...]:
    return tuple(bytes([tag, index]) * 160 for index in range(count))


def test_speech_not_yet_committed_replays_without_a_commit():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(3, 1), RATE, 3)

    assert replay.segments() == [ReplaySegment(frames(3, 1), RATE, False)]


def test_every_unsettled_commit_replays_with_its_own_audio_and_the_speech_after_it():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed()
    replay.forwarded(frames(2, 2), RATE, 2)
    replay.committed()
    replay.forwarded(frames(1, 3), RATE, 1)

    assert replay.segments() == [
        ReplaySegment(frames(2, 1), RATE, True),
        ReplaySegment(frames(2, 2), RATE, True),
        ReplaySegment(frames(1, 3), RATE, False),
    ]


def test_settling_forgets_the_acknowledged_commit_and_keeps_later_speech():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed()
    replay.forwarded(frames(2, 2), RATE, 2)

    replay.settled()

    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, False)]
    assert replay.buffered_seconds() == 2 * len(frames(1, 2)[0]) / 2 / RATE


def test_a_commit_with_nothing_new_since_the_last_one_replays_once():
    replay = CallerReplay(max_seconds=30.0)
    replay.committed()
    replay.forwarded(frames(1, 1), RATE, 1)
    replay.committed()
    replay.committed()

    assert replay.segments() == [ReplaySegment(frames(1, 1), RATE, True)]


def test_a_late_transcript_does_not_acknowledge_the_next_requested_commit():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed()
    replay.requested()
    replay.forwarded(frames(2, 2), RATE, 2)
    replay.committed()
    replay.requested()

    replay.settled()

    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, True)]
    replay.settled()
    assert replay.segments() == []
    assert replay.buffered_seconds() == 0.0


def test_commits_combined_before_one_request_settle_together():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed()
    replay.forwarded(frames(2, 2), RATE, 2)
    replay.committed()
    replay.requested()
    replay.forwarded(frames(1, 3), RATE, 1)

    replay.settled()

    assert replay.segments() == [ReplaySegment(frames(1, 3), RATE, False)]


def test_reconnect_replays_pending_commits_as_one_new_request():
    replay = CallerReplay(max_seconds=30.0)
    for tag in (1, 2):
        replay.forwarded(frames(2, tag), RATE, 2)
        replay.committed()
        replay.requested()

    replay.session_replaced()
    assert len(replay.segments()) == 2
    replay.requested()
    replay.settled()

    assert replay.segments() == []
    assert replay.buffered_seconds() == 0.0


def test_replay_reports_uncertain_coverage_when_the_provider_may_have_coalesced_requests():
    replay = CallerReplay(max_seconds=30.0)
    for tag in (1, 2):
        replay.forwarded(frames(2, tag), RATE, 2)
        replay.committed()
        replay.requested()

    assert replay.settled() == ReplaySettlement(0.04, 0.08, False)
    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, True)]
    replay.session_replaced()
    replay.requested()

    assert replay.settled() == ReplaySettlement(0.04, 0.04, True)
    assert replay.settled() == ReplaySettlement(None, None, False)
    assert replay.buffered_seconds() == 0.0


def test_a_silent_commit_after_the_settled_one_leaves_nothing_a_replay_could_repeat():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed()
    replay.requested()
    replay.forwarded(frames(2, 2), RATE, 0)
    replay.committed()
    replay.requested()

    assert replay.settled() == ReplaySettlement(0.04, 0.04, False)
    replay.session_replaced()
    replay.requested()

    assert replay.settled() == ReplaySettlement(0.0, 0.0, False)


def test_fully_evicted_commits_are_not_replayed():
    replay = CallerReplay(max_seconds=0.05)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed()
    replay.forwarded(frames(3, 2), RATE, 3)

    assert replay.segments() == [ReplaySegment(frames(3, 2)[1:], RATE, False)]


def test_eviction_preserves_speech_duration_until_the_commit_is_acknowledged(subtests):
    for rate in (8000, 24000):
        for committed_before_idle in (False, True):
            for requested in (False, True):
                with subtests.test(rate=rate, committed_before_idle=committed_before_idle, requested=requested):
                    replay = CallerReplay(max_seconds=0.05)
                    frame = b"\x01\x00" * (rate // 50)
                    replay.forwarded((frame,) * 6, rate, 6)
                    if committed_before_idle:
                        replay.committed()
                        if requested:
                            replay.requested()
                    replay.forwarded((frame,) * 5, rate, 0)
                    if not committed_before_idle:
                        replay.committed()
                        if requested:
                            replay.requested()

                    assert replay.buffered_seconds() <= 0.05
                    assert sum(len(segment.frames) for segment in replay.segments()) == 2
                    settled = replay.settled()
                    assert settled.consumed_speech_seconds == pytest.approx(0.12)
                    assert settled.available_speech_seconds == pytest.approx(0.12)
                    assert settled.ambiguous is False
                    assert replay.settled() == ReplaySettlement(None, None, False)


def test_evicted_request_frontiers_do_not_spend_the_next_turns_allowance(subtests):
    for separate_requests in (False, True):
        with subtests.test(separate_requests=separate_requests):
            replay = CallerReplay(max_seconds=0.05)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed()
            if separate_requests:
                replay.requested()
            replay.forwarded(frames(5, 2), RATE, 0)
            replay.forwarded(frames(2, 3), RATE, 2)
            replay.committed()
            replay.requested()

            assert replay.segments() == [ReplaySegment(frames(2, 3), RATE, True)]
            settled = replay.settled()
            assert settled.consumed_speech_seconds == pytest.approx(0.12 if separate_requests else 0.16)
            assert settled.available_speech_seconds == pytest.approx(0.16)
            if separate_requests:
                assert replay.segments() == [ReplaySegment(frames(2, 3), RATE, True)]
                settled = replay.settled()
                assert settled.consumed_speech_seconds == pytest.approx(0.04)
                assert settled.available_speech_seconds == pytest.approx(0.04)
            assert replay.segments() == []
            assert replay.settled() == ReplaySettlement(None, None, False)


def test_reconnect_uses_only_retained_speech_for_its_new_request(subtests):
    for later_speech in (None, 0, 2):
        with subtests.test(later_speech=later_speech):
            replay = CallerReplay(max_seconds=0.05)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed()
            replay.requested()
            if later_speech is not None:
                replay.forwarded(frames(5, 2), RATE, 0)
                replay.forwarded(frames(2, 3), RATE, later_speech)
                replay.committed()
                replay.requested()
            retained = replay.segments()

            replay.session_replaced()
            replay.requested()

            assert replay.segments() == retained
            settled = replay.settled()
            expected = 0.0 if later_speech == 0 else 0.04
            assert settled.consumed_speech_seconds == pytest.approx(expected)
            assert settled.available_speech_seconds == pytest.approx(expected)
            assert settled.ambiguous is False
            assert replay.segments() == []
            assert replay.buffered_seconds() == 0.0


def test_pending_speech_accounting_does_not_depend_on_pcm_retention():
    for actions in product(("speech", "idle", "committed", "requested", "settled"), repeat=5):
        bounded = CallerReplay(max_seconds=0.05)
        retained = CallerReplay(max_seconds=30.0)
        for action in actions:
            if action in ("speech", "idle"):
                for replay in (bounded, retained):
                    replay.forwarded(frames(3, 1), RATE, 3 if action == "speech" else 0)
            else:
                assert getattr(bounded, action)() == getattr(retained, action)(), actions
        for _ in range(5):
            assert bounded.settled() == retained.settled(), actions
        assert bounded.buffered_seconds() <= 0.05, actions


def test_transport_replays_idle_audio_without_spending_it_as_speech():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(10, 1), RATE, 0)
    replay.forwarded(frames(10, 2), RATE, 2)
    replay.committed()
    replay.requested()
    replay.forwarded(frames(5, 3), RATE, 0)
    replay.forwarded(frames(2, 4), RATE, 2)

    assert replay.segments()[0].frames == (*frames(10, 1), *frames(10, 2))
    assert replay.settled() == ReplaySettlement(0.04, 0.04, False)
    assert replay.segments() == [ReplaySegment((*frames(5, 3), *frames(2, 4)), RATE, False)]
    replay.committed()
    replay.requested()
    assert replay.settled() == ReplaySettlement(0.04, 0.04, False)


def test_a_wordless_commit_has_zero_speech_not_an_unknown_duration():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(10, 1), RATE, 0)
    replay.committed()
    replay.requested()

    assert replay.settled() == ReplaySettlement(0.0, 0.0, False)
    assert replay.settled() == ReplaySettlement(None, None, False)
