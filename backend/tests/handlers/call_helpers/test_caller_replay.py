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
    replay.committed(False, 10.0)
    replay.forwarded(frames(2, 2), RATE, 2)
    replay.committed(False, 10.0)
    replay.forwarded(frames(1, 3), RATE, 1)

    assert replay.segments() == [
        ReplaySegment(frames(2, 1), RATE, True),
        ReplaySegment(frames(2, 2), RATE, True),
        ReplaySegment(frames(1, 3), RATE, False),
    ]


def test_rejecting_latest_commit_preserves_prior_debt_and_following_speech(subtests):
    for seconds, prior, reconnect in product((0.05, 30), (False, True), (False, True)):
        with subtests.test(seconds=seconds, prior=prior, reconnect=reconnect):
            replay = CallerReplay(max_seconds=seconds)
            if prior:
                replay.forwarded(frames(2, 1), RATE, 2)
                replay.committed(False, 10.0)
                replay.requested()
            replay.forwarded(frames(6, 2), RATE, 6)
            replay.committed(False, 10.0)
            replay.forwarded(frames(1, 3), RATE, 1)
            if reconnect:
                replay.session_replaced()
            expected = [ReplaySegment(frames(1, 3), RATE, False)]
            if prior and seconds == 30:
                expected.insert(0, ReplaySegment(frames(2, 1), RATE, True))

            replay.reject_latest_commit()

            assert replay.segments() == expected
            replay.session_replaced()
            assert replay.segments() == expected
            assert replay.buffered_seconds() == pytest.approx(
                sum(len(frame) / (RATE * 2) for segment in expected for frame in segment.frames)
            )
            replay.committed(False, 10.0)
            replay.requested()
            settled = replay.settled(None)
            expected_seconds = 0.06 if prior and seconds == 30 else 0.02
            assert settled.consumed_speech_seconds == pytest.approx(expected_seconds)


def test_native_input_settlement_preserves_expired_recognition_and_later_speech(subtests):
    for seconds, coalesced, old_provisional, new_provisional in product(
        (0.05, 30),
        (False, True),
        (False, True),
        (False, True),
    ):
        with subtests.test(seconds=seconds, coalesced=coalesced, old=old_provisional, new=new_provisional):
            replay = CallerReplay(max_seconds=seconds)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed(old_provisional, 10.0)
            replay.bind_input("input_0123")
            replay.reject_latest_commit()
            replay.forwarded(frames(2, 2), RATE, 2)
            assert not replay.is_current_input("input_0123")
            replay.committed(new_provisional, 20.0)
            replay.bind_input("input_0123" if coalesced else "input_4567")
            replay.requested()

            assert replay.is_current_input("input_0123") is coalesced
            assert replay.settled("input_unknown") is None
            assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, True)]
            settled = replay.settled("input_0123")
            expected = 0.16 if coalesced else 0.12
            assert settled.consumed_speech_seconds == pytest.approx(expected)
            assert settled.available_speech_seconds == pytest.approx(expected)
            assert settled.ambiguous is False
            assert settled.provisional is (old_provisional and (not coalesced or new_provisional))
            assert settled.started_at == 10.0
            assert replay.settled("input_0123") is None
            if not coalesced:
                assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, True)]
                settled = replay.settled("input_4567")
                assert settled.consumed_speech_seconds == pytest.approx(0.04)
                assert settled.provisional is new_provisional
                assert settled.started_at == 20.0
            assert replay.segments() == []
            assert replay.settled("input_0123") is None
            assert replay.settled("input_4567") is None

    for seconds, rejected, old_provisional, new_provisional, coalesced in product(
        (0.05, 0.1, 30),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
    ):
        with subtests.test(
            seconds=seconds,
            rejected=rejected,
            old=old_provisional,
            new=new_provisional,
            reconnect=True,
            coalesced=coalesced,
        ):
            replay = CallerReplay(max_seconds=seconds)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed(old_provisional, 10.0)
            replay.bind_input("input_0123")
            if rejected:
                replay.reject_latest_commit()
            replay.forwarded(frames(2, 2), RATE, 2)
            replay.committed(new_provisional, 20.0)
            replay.bind_input("input_0123" if coalesced else "input_4567")
            replay.requested()
            retained = replay.segments()
            old_retained = not rejected and seconds > 0.05
            assert len(retained) == 2 if old_retained else len(retained) == 1

            replay.session_replaced()

            assert replay.segments() == retained
            assert replay.settled("input_0123") is None
            assert replay.settled("input_4567") is None
            assert replay.segments() == retained
            for _ in retained:
                replay.bind_input("input_rebound")
            replay.requested()
            assert replay.settled("input_0123") is None
            assert replay.settled("input_4567") is None
            assert replay.is_current_input("input_rebound")
            settled = replay.settled("input_rebound")
            expected = sum(len(frame) / (RATE * 2) for segment in retained for frame in segment.frames)
            assert settled.consumed_speech_seconds == pytest.approx(expected)
            assert settled.available_speech_seconds == pytest.approx(expected)
            assert settled.provisional is (new_provisional and (not old_retained or old_provisional))
            assert settled.started_at == (10.0 if old_retained or coalesced else 20.0)
            assert replay.segments() == []
            assert replay.settled("input_rebound") is None


def test_distinct_input_onsets_do_not_depend_on_transcript_arrival_order(subtests):
    for old_start, new_start, newer_first in product((None, 10.0), (None, 20.0), (False, True)):
        with subtests.test(old_start=old_start, new_start=new_start, newer_first=newer_first):
            replay = CallerReplay(max_seconds=0.05)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed(False, old_start)
            replay.bind_input("input_0123")
            replay.forwarded(frames(2, 2), RATE, 2)
            replay.committed(True, new_start)
            replay.bind_input("input_4567")
            if not newer_first:
                older = replay.settled("input_0123")
                assert older.started_at == old_start
                assert older.consumed_speech_seconds == pytest.approx(0.12)

            newer = replay.settled("input_4567")

            assert newer.started_at == new_start
            assert newer.consumed_speech_seconds == pytest.approx(0.16 if newer_first else 0.04)
            assert newer.provisional is (not newer_first)
            assert replay.settled("input_0123") is None
            assert replay.settled("input_4567") is None
            assert replay.segments() == []


def test_unknown_input_start_cannot_be_replaced_by_a_later_coalesced_onset(subtests):
    for starts, reconnect in product(((None, 20.0), (10.0, None), (0.0, 20.0)), (False, True)):
        with subtests.test(starts=starts, reconnect=reconnect):
            replay = CallerReplay(max_seconds=0.05)
            for tag, started_at in enumerate(starts, 1):
                replay.forwarded(frames(3, tag), RATE, 3)
                replay.committed(True, started_at)
                replay.bind_input("input_0123")
            if reconnect:
                replay.session_replaced()
                for _ in replay.segments():
                    replay.bind_input("input_rebound")
            settled = replay.settled("input_rebound" if reconnect else "input_0123")
            assert settled.started_at == (0.0 if starts[0] == 0.0 else None)


def test_settling_forgets_the_acknowledged_commit_and_keeps_later_speech():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed(False, 10.0)
    replay.forwarded(frames(2, 2), RATE, 2)

    replay.settled(None)

    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, False)]
    assert replay.buffered_seconds() == 2 * len(frames(1, 2)[0]) / 2 / RATE


def test_a_commit_with_nothing_new_since_the_last_one_replays_once():
    replay = CallerReplay(max_seconds=30.0)
    replay.committed(False, 10.0)
    replay.forwarded(frames(1, 1), RATE, 1)
    replay.committed(False, 10.0)
    replay.committed(False, 20.0)

    assert replay.segments() == [ReplaySegment(frames(1, 1), RATE, True)]
    assert replay.settled(None).started_at == 10.0


def test_a_late_transcript_does_not_acknowledge_the_next_requested_commit():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed(False, 10.0)
    replay.requested()
    replay.forwarded(frames(2, 2), RATE, 2)
    replay.committed(False, 20.0)
    replay.requested()

    assert replay.settled(None).started_at == 10.0

    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, True)]
    assert replay.settled(None).started_at == 20.0
    assert replay.segments() == []
    assert replay.buffered_seconds() == 0.0


def test_commits_combined_before_one_request_settle_together():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed(False, 10.0)
    replay.forwarded(frames(2, 2), RATE, 2)
    replay.committed(False, 20.0)
    replay.requested()
    replay.forwarded(frames(1, 3), RATE, 1)

    assert replay.settled(None).started_at == 10.0

    assert replay.segments() == [ReplaySegment(frames(1, 3), RATE, False)]


def test_reconnect_replays_pending_commits_as_one_new_request():
    replay = CallerReplay(max_seconds=30.0)
    for tag in (1, 2):
        replay.forwarded(frames(2, tag), RATE, 2)
        replay.committed(False, 10.0)
        replay.requested()

    replay.session_replaced()
    assert len(replay.segments()) == 2
    replay.requested()
    replay.settled(None)

    assert replay.segments() == []
    assert replay.buffered_seconds() == 0.0


def test_replay_reports_uncertain_coverage_when_the_provider_may_have_coalesced_requests():
    replay = CallerReplay(max_seconds=30.0)
    for tag in (1, 2):
        replay.forwarded(frames(2, tag), RATE, 2)
        replay.committed(False, 10.0)
        replay.requested()

    assert replay.settled(None) == ReplaySettlement(0.04, 0.08, False, False, 10.0)
    assert replay.segments() == [ReplaySegment(frames(2, 2), RATE, True)]
    replay.session_replaced()
    replay.requested()

    assert replay.settled(None) == ReplaySettlement(0.04, 0.04, True, False, None)
    assert replay.settled(None) == ReplaySettlement(None, None, False, False, None)
    assert replay.buffered_seconds() == 0.0


def test_a_silent_commit_after_the_settled_one_leaves_nothing_a_replay_could_repeat():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed(False, 10.0)
    replay.requested()
    replay.forwarded(frames(2, 2), RATE, 0)
    replay.committed(False, 10.0)
    replay.requested()

    assert replay.settled(None) == ReplaySettlement(0.04, 0.04, False, False, 10.0)
    replay.session_replaced()
    replay.requested()

    assert replay.settled(None) == ReplaySettlement(0.0, 0.0, False, False, 10.0)


def test_fully_evicted_commits_are_not_replayed():
    replay = CallerReplay(max_seconds=0.05)
    replay.forwarded(frames(2, 1), RATE, 2)
    replay.committed(False, 10.0)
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
                        replay.committed(False, 10.0)
                        if requested:
                            replay.requested()
                    replay.forwarded((frame,) * 5, rate, 0)
                    if not committed_before_idle:
                        replay.committed(False, 10.0)
                        if requested:
                            replay.requested()

                    assert replay.buffered_seconds() <= 0.05
                    assert sum(len(segment.frames) for segment in replay.segments()) == 2
                    settled = replay.settled(None)
                    assert settled.consumed_speech_seconds == pytest.approx(0.12)
                    assert settled.available_speech_seconds == pytest.approx(0.12)
                    assert settled.ambiguous is False
                    assert replay.settled(None) == ReplaySettlement(None, None, False, False, None)


def test_evicted_request_frontiers_do_not_spend_the_next_turns_allowance(subtests):
    for separate_requests in (False, True):
        with subtests.test(separate_requests=separate_requests):
            replay = CallerReplay(max_seconds=0.05)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed(False, 10.0)
            if separate_requests:
                replay.requested()
            replay.forwarded(frames(5, 2), RATE, 0)
            replay.forwarded(frames(2, 3), RATE, 2)
            replay.committed(False, 10.0)
            replay.requested()

            assert replay.segments() == [ReplaySegment(frames(2, 3), RATE, True)]
            settled = replay.settled(None)
            assert settled.consumed_speech_seconds == pytest.approx(0.12 if separate_requests else 0.16)
            assert settled.available_speech_seconds == pytest.approx(0.16)
            if separate_requests:
                assert replay.segments() == [ReplaySegment(frames(2, 3), RATE, True)]
                settled = replay.settled(None)
                assert settled.consumed_speech_seconds == pytest.approx(0.04)
                assert settled.available_speech_seconds == pytest.approx(0.04)
            assert replay.segments() == []
            assert replay.settled(None) == ReplaySettlement(None, None, False, False, None)


def test_reconnect_uses_only_retained_speech_for_its_new_request(subtests):
    for later_speech in (None, 0, 2):
        with subtests.test(later_speech=later_speech):
            replay = CallerReplay(max_seconds=0.05)
            replay.forwarded(frames(6, 1), RATE, 6)
            replay.committed(False, 10.0)
            replay.requested()
            if later_speech is not None:
                replay.forwarded(frames(5, 2), RATE, 0)
                replay.forwarded(frames(2, 3), RATE, later_speech)
                replay.committed(False, 10.0)
                replay.requested()
            retained = replay.segments()

            replay.session_replaced()
            replay.requested()

            assert replay.segments() == retained
            settled = replay.settled(None)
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
            elif action == "committed":
                bounded.committed(False, 10.0)
                retained.committed(False, 10.0)
            else:
                bounded_result = getattr(bounded, action)(None) if action == "settled" else getattr(bounded, action)()
                retained_result = (
                    getattr(retained, action)(None) if action == "settled" else getattr(retained, action)()
                )
                assert bounded_result == retained_result, actions
        for _ in range(5):
            assert bounded.settled(None) == retained.settled(None), actions
        assert bounded.buffered_seconds() <= 0.05, actions


def test_transport_replays_idle_audio_without_spending_it_as_speech():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(10, 1), RATE, 0)
    replay.forwarded(frames(10, 2), RATE, 2)
    replay.committed(False, 10.0)
    replay.requested()
    replay.forwarded(frames(5, 3), RATE, 0)
    replay.forwarded(frames(2, 4), RATE, 2)

    assert replay.segments()[0].frames == (*frames(10, 1), *frames(10, 2))
    assert replay.settled(None) == ReplaySettlement(0.04, 0.04, False, False, 10.0)
    assert replay.segments() == [ReplaySegment((*frames(5, 3), *frames(2, 4)), RATE, False)]
    replay.committed(False, 10.0)
    replay.requested()
    assert replay.settled(None) == ReplaySettlement(0.04, 0.04, False, False, 10.0)


def test_a_wordless_commit_has_zero_speech_not_an_unknown_duration():
    replay = CallerReplay(max_seconds=30.0)
    replay.forwarded(frames(10, 1), RATE, 0)
    replay.committed(False, 10.0)
    replay.requested()

    assert replay.settled(None) == ReplaySettlement(0.0, 0.0, False, False, 10.0)
    assert replay.settled(None) == ReplaySettlement(None, None, False, False, None)
