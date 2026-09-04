from itertools import product

import pytest

from src.ai.eou.detector import SAMPLE_RATE, WINDOW_SAMPLES
from src.config import CONFIG
from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.caller_turn_engine import (
    EOU_WINDOW_SECONDS,
    CallerResumedAfterCommit,
    CallerTurnEngine,
    CallerTurnState,
    CommitCallerTurn,
    ForwardCallerAudio,
    MarkSpeechStopped,
    NotifyCallerSpeaking,
    ReplyKindEnum,
    RequestReply,
    ScoreEndpoint,
    StopSelfSpeech,
)
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_MS,
    MANUAL_BARGE_IN_MIN_VOICE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MIC_BUFFER_FRAMES,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_REASK_AFTER_MS,
    MANUAL_RESUME_AFTER_COMMIT_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
)

RATE = 8000
FRAME = bytes(320)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance_ms(self, ms):
        self.now += ms / 1000


def engine(clock=None):
    return CallerTurnEngine(clock=clock or FakeClock())


def kinds(intents):
    return [type(i) for i in intents]


def take(intents, wanted):
    return [i for i in intents if isinstance(i, wanted)]


def reach_endpointing(e):
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    return e.voice_ended()


def test_a_finished_utterance_commits_once_and_asks_for_the_reply():
    e = engine()
    intents = reach_endpointing(e)
    scored = e.endpoint_scored(e.score_in_flight, True, 0.91)

    assert kinds(intents) == [NotifyCallerSpeaking, ScoreEndpoint]
    assert kinds(scored) == [MarkSpeechStopped, CommitCallerTurn, RequestReply]
    assert scored[1].reason is EndpointReasonEnum.MODEL
    assert scored[2].kind is ReplyKindEnum.TURN
    assert e.state is CallerTurnState.AWAITING_REPLY


def test_an_unfinished_utterance_is_left_open_and_rescored_rather_than_cut_off(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, False, 0.02)

    assert e.state is CallerTurnState.ENDPOINTING
    assert e.tick() == []

    clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
    rescored = e.tick()

    assert kinds(rescored) == [ScoreEndpoint]
    assert e.endpoint_scored(e.score_in_flight, True, 0.88)[1].reason is EndpointReasonEnum.RESCORE


def test_a_missed_endpoint_is_never_slower_than_the_provider_window():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, False, 0.01)

    clock.advance_ms(CALL_VAD_SILENCE_MS)
    capped = e.tick()

    assert take(capped, CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP


def test_the_cap_is_measured_from_the_start_of_trailing_silence():
    clock = FakeClock()
    e = engine(clock)
    e.caller_audio(FRAME, RATE)
    e.voice_started()

    clock.advance_ms(MANUAL_SPECULATIVE_SILENCE_MS)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.endpoint_scored(score.score_id, False, 0.01)
    clock.advance_ms(MANUAL_ENDPOINT_SILENCE_MS - MANUAL_SPECULATIVE_SILENCE_MS)
    e.voice_ended()

    clock.advance_ms(CALL_VAD_SILENCE_MS - MANUAL_ENDPOINT_SILENCE_MS - 1)
    assert take(e.tick(), CommitCallerTurn) == []
    clock.advance_ms(1)
    capped = take(e.tick(), CommitCallerTurn)

    assert capped[0].reason is EndpointReasonEnum.CAP


def test_the_three_rung_policy_never_repeats_its_last_threshold_at_the_cap(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    scores = [take(reach_endpointing(e), ScoreEndpoint)[0]]

    for expected_rung in range(3):
        score = scores[-1]
        assert score.rung == expected_rung
        e.endpoint_scored(score.score_id, False, 0.01)
        clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
        emitted = e.tick()
        if expected_rung < 2:
            scores.append(take(emitted, ScoreEndpoint)[0])

    assert len(scores) == 3
    assert take(emitted, ScoreEndpoint) == []
    assert take(emitted, CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP


def test_our_own_clip_can_never_commit_a_caller_turn():
    e = engine()
    e.self_speech_started()

    emitted = [*e.caller_audio(FRAME, RATE), *e.voice_ended(), *e.tick()]

    assert take(emitted, CommitCallerTurn) == []
    assert e.state is CallerTurnState.SELF_SPEAKING


def test_a_short_onset_during_our_clip_is_an_echo_blip_and_cannot_abort_it():
    clock = FakeClock()
    e = engine(clock)
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)

    started = e.voice_started()
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS - 20)
    during = e.caller_audio(FRAME, RATE)
    ended = e.voice_ended()
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
    after = e.caller_audio(FRAME, RATE)
    resumed = e.self_speech_finished()

    assert started == during == ended == after == resumed == []
    assert e.state is CallerTurnState.LISTENING


def test_a_caller_who_keeps_talking_over_our_clip_barges_in_and_keeps_their_first_syllable():
    clock = FakeClock()
    e = engine(clock)
    e.self_speech_started()
    echo = [bytes([9, 0]) * 160 for _ in range(3)]
    debounce = [bytes([1 + i, 0]) * 160 for i in range(3)]
    for frame in (*echo, *debounce):
        clock.advance_ms(20)
        e.caller_audio(frame, RATE)

    started = e.voice_started()
    spoken: list[bytes] = []
    emitted: list = []
    while not emitted:
        clock.advance_ms(20)
        frame = bytes([10 + len(spoken), 0]) * 160
        spoken.append(frame)
        emitted = e.caller_audio(frame, RATE)

    assert started == []
    assert kinds(emitted) == [StopSelfSpeech, NotifyCallerSpeaking, ForwardCallerAudio]
    assert take(emitted, NotifyCallerSpeaking)[0].speaking is True
    assert take(emitted, ForwardCallerAudio)[0].frames == (*debounce, *spoken)
    assert len(spoken) * 20 == MANUAL_BARGE_IN_MIN_VOICE_MS
    assert e.state is CallerTurnState.SPEAKING


def test_a_barged_in_turn_commits_like_any_other():
    clock = FakeClock()
    e = engine(clock)
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    emitted: list = []
    while not emitted:
        clock.advance_ms(20)
        emitted = e.caller_audio(FRAME, RATE)

    closed = e.voice_ended()
    score = take(closed, ScoreEndpoint)[0]
    committed = e.endpoint_scored(score.score_id, True, 0.9)

    assert take(committed, CommitCallerTurn)[0].reason is EndpointReasonEnum.MODEL
    assert take(committed, RequestReply)[0].kind is ReplyKindEnum.TURN


def test_a_barge_right_after_we_cut_the_caller_off_is_blamed_on_that_commit():
    clock = FakeClock()
    e = engine(clock)
    commit_a_turn(e, clock)
    e.self_speech_started()
    clock.advance_ms(100)
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    emitted: list = []
    while not emitted:
        clock.advance_ms(20)
        emitted = e.caller_audio(FRAME, RATE)

    resumed = take(emitted, CallerResumedAfterCommit)[0]

    assert resumed.after_ms == pytest.approx(100)
    assert resumed.reason is EndpointReasonEnum.MODEL


def test_our_clip_ending_first_still_discards_what_the_caller_started_to_say():
    clock = FakeClock()
    e = engine(clock)
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    clock.advance_ms(100)
    e.caller_audio(FRAME, RATE)

    resumed = e.self_speech_finished()
    after = e.caller_audio(FRAME, RATE)

    assert resumed == []
    assert take(after, ForwardCallerAudio)[0].frames == (FRAME,)
    assert e.state is CallerTurnState.LISTENING


def test_a_barge_after_a_capped_turn_restarts_the_score_ladder_at_rung_zero(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    score = take(reach_endpointing(e), ScoreEndpoint)[0]

    for rung in range(3):
        assert score.rung == rung
        e.endpoint_scored(score.score_id, False, 0.01)
        clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
        emitted = e.tick()
        if rung < 2:
            score = take(emitted, ScoreEndpoint)[0]

    assert take(emitted, CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP
    assert e.rescores == 3

    e.self_speech_started()
    assert e.voice_started() == []  # carrier echo is not a barge-in signal
    e.self_speech_finished()
    e.voice_started()  # genuine speech continuing after the echo tail gets a fresh onset
    speculative = take(e.silence_began(), ScoreEndpoint)[0]

    assert speculative.rung == 0
    assert speculative.threshold == 0.5


def test_a_barge_over_our_clip_discards_a_verdict_measured_before_the_clip():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    stale = take(e.silence_began(), ScoreEndpoint)[0]
    e.endpoint_scored(stale.score_id, True, 0.99)
    assert e.speculative_verdict == (True, 0.99)

    e.self_speech_started()
    assert e.voice_started() == []
    e.self_speech_finished()
    e.voice_started()
    closed = e.voice_ended()

    assert e.speculative_verdict is None
    assert take(closed, CommitCallerTurn) == []
    assert take(closed, ScoreEndpoint)[0].rung == 0


def test_audio_during_our_clip_is_discarded_but_continuing_speech_starts_cleanly_after_it():
    e = engine()
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    e.self_speech_finished()

    resumed = e.caller_audio(FRAME, RATE)

    assert take(resumed, ForwardCallerAudio)[0].frames == (FRAME,)


def test_a_caller_who_stays_silent_through_our_clip_never_replays_the_echo():
    e = engine()
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)

    e.self_speech_finished()

    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)
    assert e.state is CallerTurnState.LISTENING


def test_audio_is_withheld_while_a_reply_is_owed_and_delivered_when_it_lands():
    e = engine()
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)

    held = e.caller_audio(FRAME, RATE)
    e.reply_finished()
    drained = e.caller_audio(FRAME, RATE)

    assert take(held, ForwardCallerAudio) == []
    assert take(drained, ForwardCallerAudio)[0].frames == (FRAME, FRAME)


def test_audio_held_during_our_own_clip_is_discarded_not_replayed_at_the_provider():
    e = engine()
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)
    e.caller_audio(FRAME, RATE)

    e.self_speech_started()
    e.self_speech_finished()

    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


def test_a_stuck_gate_cannot_grow_without_bound():
    e = engine()
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)

    for _ in range(MANUAL_MIC_BUFFER_FRAMES * 3):
        e.caller_audio(FRAME, RATE)
    e.reply_finished()

    assert len(take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames) == MANUAL_MIC_BUFFER_FRAMES + 1


def test_a_stalled_reply_is_reasked_exactly_once():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)

    clock.advance_ms(MANUAL_REASK_AFTER_MS - 10)
    early = e.tick()
    clock.advance_ms(20)
    due = e.tick()
    clock.advance_ms(MANUAL_REASK_AFTER_MS * 3)
    again = e.tick()

    assert early == []
    assert take(due, RequestReply)[0].kind is ReplyKindEnum.REASK
    assert again == []


def test_a_reply_that_arrived_is_never_reasked():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)
    e.reply_started()

    clock.advance_ms(MANUAL_REASK_AFTER_MS * 3)

    assert take(e.tick(), RequestReply) == []


def test_a_stale_score_from_a_previous_turn_is_ignored():
    e = engine()
    reach_endpointing(e)
    stale = e.score_in_flight

    e.voice_started()
    e.voice_ended()

    assert take(e.endpoint_scored(stale, True, 0.99), CommitCallerTurn) == []


def test_a_speculative_score_starts_inside_the_debounce_window():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()

    speculative = e.silence_began()

    assert kinds(speculative) == [ScoreEndpoint]
    assert e.state is CallerTurnState.SPEAKING


def test_a_verdict_that_arrives_early_commits_the_instant_the_endpoint_fires():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    e.silence_began()
    early = e.endpoint_scored(e.score_in_flight, True, 0.93)

    closed = e.voice_ended()

    assert early == []
    assert take(closed, ScoreEndpoint) == []
    assert take(closed, CommitCallerTurn)[0].probability == 0.93


def test_a_caller_who_resumes_discards_the_speculative_verdict():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    e.silence_began()
    e.endpoint_scored(e.score_in_flight, True, 0.93)

    e.voice_started()
    closed = e.voice_ended()

    assert e.speculative_verdict is None
    assert take(closed, CommitCallerTurn) == []
    assert take(closed, ScoreEndpoint)


def test_an_early_verdict_of_incomplete_leaves_the_turn_open_and_rescores(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    e.silence_began()
    e.endpoint_scored(e.score_in_flight, False, 0.04)

    clock.advance_ms(40)  # speculative score at 60ms; acoustic close at 100ms
    closed = e.voice_ended()

    assert take(closed, CommitCallerTurn) == []
    assert take(closed, ScoreEndpoint) == []
    assert e.state is CallerTurnState.ENDPOINTING
    assert e.rescores == 1

    clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS - 41)
    assert e.tick() == []
    clock.advance_ms(1)
    assert take(e.tick(), ScoreEndpoint)


def test_only_one_speculative_score_is_ever_in_flight():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()

    first = e.silence_began()
    second = e.silence_began()

    assert kinds(first) == [ScoreEndpoint]
    assert second == []


def test_a_verdict_from_a_mid_sentence_pause_is_never_reused_after_the_caller_kept_talking():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    e.silence_began()
    e.endpoint_scored(e.score_in_flight, True, 0.93)

    e.caller_audio(FRAME, RATE)
    rescored = e.silence_began()
    closed = e.voice_ended()

    assert kinds(rescored) == [ScoreEndpoint]
    assert take(closed, CommitCallerTurn) == []


def test_a_delayed_verdict_from_before_resumed_speech_cannot_settle_the_next_pause():
    e = engine()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    stale = take(e.silence_began(), ScoreEndpoint)[0]

    assert e.voice_started() == []  # internal resume edge, not a second speaking notification
    assert e.endpoint_scored(stale.score_id, True, 0.99) == []
    fresh = take(e.silence_began(), ScoreEndpoint)[0]
    closed = e.voice_ended()

    assert fresh.score_id != stale.score_id
    assert take(closed, CommitCallerTurn) == []
    assert e.score_in_flight == fresh.score_id


def commit_a_turn(e, clock):
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    emitted = e.voice_ended()
    score = take(emitted, ScoreEndpoint)[0]
    return e.endpoint_scored(score.score_id, True, 0.99)


def test_a_caller_still_talking_right_after_we_closed_their_turn_is_recorded():
    clock = FakeClock()
    e = engine(clock)
    assert take(commit_a_turn(e, clock), CommitCallerTurn)

    clock.advance_ms(MANUAL_RESUME_AFTER_COMMIT_MS - 100)
    resumed = take(e.voice_started(), CallerResumedAfterCommit)

    assert len(resumed) == 1
    assert resumed[0].reason is EndpointReasonEnum.MODEL
    assert resumed[0].rung == 0
    assert resumed[0].after_ms == pytest.approx(MANUAL_RESUME_AFTER_COMMIT_MS - 100)


def test_a_resume_after_a_rescored_commit_preserves_the_exact_rung(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    first = take(reach_endpointing(e), ScoreEndpoint)[0]
    e.endpoint_scored(first.score_id, False, 0.1)
    clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
    second = take(e.tick(), ScoreEndpoint)[0]
    e.endpoint_scored(second.score_id, True, 0.99)

    clock.advance_ms(100)
    resumed = take(e.voice_started(), CallerResumedAfterCommit)

    assert resumed[0].reason is EndpointReasonEnum.RESCORE
    assert resumed[0].rung == 1


def test_a_caller_who_answers_after_a_normal_pause_is_not_counted_as_cut_off():
    clock = FakeClock()
    e = engine(clock)
    commit_a_turn(e, clock)

    clock.advance_ms(MANUAL_RESUME_AFTER_COMMIT_MS + 1)

    assert take(e.voice_started(), CallerResumedAfterCommit) == []


def test_one_commit_can_only_be_blamed_once():
    clock = FakeClock()
    e = engine(clock)
    commit_a_turn(e, clock)

    clock.advance_ms(50)
    first = take(e.voice_started(), CallerResumedAfterCommit)
    clock.advance_ms(50)
    second = take(e.voice_started(), CallerResumedAfterCommit)

    assert len(first) == 1
    assert second == []


EVENTS = {
    "audio": lambda e: e.caller_audio(FRAME, RATE),
    "voice_started": lambda e: e.voice_started(),
    "voice_ended": lambda e: e.voice_ended(),
    "silence_began": lambda e: e.silence_began(),
    "score_complete": lambda e: e.endpoint_scored(e.score_in_flight, True, 0.9),
    "score_incomplete": lambda e: e.endpoint_scored(e.score_in_flight, False, 0.1),
    "reply_started": lambda e: e.reply_started() or [],
    "reply_finished": lambda e: e.reply_finished(),
    "self_speech_started": lambda e: e.self_speech_started() or [],
    "self_speech_finished": lambda e: e.self_speech_finished(),
    "tick": lambda e: e.tick(),
}


@pytest.mark.parametrize("sequence", list(product(sorted(EVENTS), repeat=3)))
def test_a_resume_is_only_ever_blamed_on_a_commit_that_actually_happened(sequence):
    clock = FakeClock()
    e = engine(clock)
    commits = 0

    for name in sequence:
        emitted = EVENTS[name](e) or []
        commits += len(take(emitted, CommitCallerTurn))
        for resumed in take(emitted, CallerResumedAfterCommit):
            assert commits > 0
            assert 0 <= resumed.after_ms <= MANUAL_RESUME_AFTER_COMMIT_MS
        clock.advance_ms(120)


@pytest.mark.parametrize("sequence", list(product(sorted(EVENTS), repeat=3)))
def test_a_turn_can_only_ever_be_committed_out_of_the_endpointing_state(sequence):
    clock = FakeClock()
    e = engine(clock)

    for name in sequence:
        before = e.state
        emitted = EVENTS[name](e) or []
        clock.advance_ms(120)
        if take(emitted, CommitCallerTurn):
            assert before is CallerTurnState.ENDPOINTING or name == "voice_ended"
            assert before is not CallerTurnState.SELF_SPEAKING
            assert before is not CallerTurnState.AWAITING_REPLY
            assert before is not CallerTurnState.LISTENING


@pytest.mark.parametrize("sequence", list(product(sorted(EVENTS), repeat=3)))
def test_every_commit_carries_the_latency_mark_that_makes_it_observable(sequence):
    e = engine()

    for name in sequence:
        emitted = EVENTS[name](e) or []
        if take(emitted, CommitCallerTurn):
            assert kinds(emitted).index(MarkSpeechStopped) < kinds(emitted).index(CommitCallerTurn)


@pytest.mark.parametrize("sequence", list(product(sorted(EVENTS), repeat=3)))
def test_no_event_sequence_commits_the_same_turn_twice(sequence):
    e = engine()
    commits = 0

    for name in sequence:
        emitted = EVENTS[name](e) or []
        if name == "voice_ended" and e.state is CallerTurnState.ENDPOINTING:
            commits = 0
        commits += len(take(emitted, CommitCallerTurn))
        assert commits <= 1


@pytest.mark.parametrize("sequence", list(product(sorted(EVENTS), repeat=3)))
def test_provider_audio_is_only_ever_emitted_by_the_ingest_path(sequence):
    e = engine()

    for name in sequence:
        emitted = EVENTS[name](e) or []
        if name != "audio":
            assert take(emitted, ForwardCallerAudio) == []


def test_the_engines_scoring_window_matches_the_model_it_feeds():
    assert EOU_WINDOW_SECONDS == WINDOW_SAMPLES / SAMPLE_RATE


def test_a_new_turns_speculative_score_starts_at_the_first_rung_again(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    first = take(e.voice_ended(), ScoreEndpoint)[0]
    assert first.threshold == 0.5

    e.endpoint_scored(first.score_id, False, 0.2)
    clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
    rescore = take(e.tick(), ScoreEndpoint)[0]
    assert rescore.threshold == 0.7
    e.endpoint_scored(rescore.score_id, True, 0.99)
    e.reply_started()
    e.reply_finished()

    e.caller_audio(FRAME, RATE)
    e.voice_started()
    speculative = take(e.silence_began(), ScoreEndpoint)[0]

    assert speculative.threshold == 0.5


def test_a_failed_score_returns_the_turn_to_the_ladder():
    clock = FakeClock()
    e = engine(clock)
    score = take(reach_endpointing(e), ScoreEndpoint)[0]

    assert e.score_failed(score.score_id) == []
    assert e.score_in_flight is None

    clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
    assert take(e.tick(), ScoreEndpoint)


def test_a_stale_failure_never_clears_a_newer_score():
    clock = FakeClock()
    e = engine(clock)
    score = take(reach_endpointing(e), ScoreEndpoint)[0]

    assert e.score_failed(score.score_id + 999) == []
    assert e.score_in_flight == score.score_id
