from itertools import product

import pytest

from src.ai.eou.detector import SAMPLE_RATE, WINDOW_SAMPLES
from src.config import CONFIG
from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.caller_replay import CallerReplay
from src.handlers.call_helpers.caller_turn_engine import (
    EOU_WINDOW_SECONDS,
    RECOGNITION_PREFIX_MS,
    CallerResumedAfterCommit,
    CallerTurnEngine,
    CallerTurnState,
    CommitCallerTurn,
    ConfirmCallerTurn,
    ForwardCallerAudio,
    MarkSpeechStopped,
    NotifyCallerSpeaking,
    ProvisionalTurnLapsed,
    RequestReply,
    ResetCallerVoiceSource,
    ScoreEndpoint,
    StopSelfSpeech,
    YieldOwnSpeech,
)
from src.handlers.call_helpers.caller_vad import CallerVad, VadEvent
from src.handlers.call_helpers.constants import (
    CALL_VAD_SILENCE_EXTENSION_MS,
    CALL_VAD_SILENCE_MS,
    MANUAL_BARGE_IN_MIN_VOICE_MS,
    MANUAL_ENDPOINT_SILENCE_MS,
    MANUAL_MIC_BUFFER_FRAMES,
    MANUAL_MISSED_ENDPOINT_RESCORE_MS,
    MANUAL_PROVISIONAL_WAIT_MS,
    MANUAL_RESUME_AFTER_COMMIT_MS,
    MANUAL_SPECULATIVE_SILENCE_MS,
    MANUAL_SPEECH_LOOKBACK_MS,
    MANUAL_SPEECH_ONSET_MS,
    eou_rung_thresholds,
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


def engine(clock=None, echo_free_input=True, reference_voice=False):
    return CallerTurnEngine(
        clock=clock or FakeClock(),
        echo_free_input=echo_free_input,
        reference_voice=reference_voice,
    )


def kinds(intents):
    return [type(i) for i in intents]


def take(intents, wanted):
    return [i for i in intents if isinstance(i, wanted)]


def reach_endpointing(e):
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    return e.voice_ended()


def test_a_finished_utterance_commits_once_and_asks_for_the_reply():
    e = engine()
    started_at = e.clock()
    intents = reach_endpointing(e)
    e.clock.advance_ms(700)
    scored = e.endpoint_scored(e.score_in_flight, True, 0.91)

    assert kinds(intents) == [NotifyCallerSpeaking, ScoreEndpoint]
    assert kinds(scored) == [MarkSpeechStopped, CommitCallerTurn, RequestReply]
    assert scored[1].reason is EndpointReasonEnum.MODEL
    assert scored[1].started_at == started_at - MANUAL_SPEECH_ONSET_MS / 1000
    assert scored[2] == RequestReply(False)
    assert e.state is CallerTurnState.AWAITING_REPLY


def test_commit_receiver_onset_estimate_accounts_for_vad_debounce():
    for began, echo_free, own_speech in product((9.97, 10.1), (False, True), (False, True)):
        clock = FakeClock()
        clock.now = began
        e = engine(clock, echo_free_input=echo_free)
        vad = CallerVad()
        if own_speech:
            e.self_speech_started()
        for _ in range(MANUAL_SPEECH_ONSET_MS // 20):
            clock.advance_ms(20)
            e.caller_audio(FRAME, RATE)
            event = vad.observe(True, 20)
            if event is VadEvent.SPEECH_STARTED:
                e.voice_started()
        assert event is VadEvent.SPEECH_STARTED
        notified_at = clock()
        assert notified_at == pytest.approx(began + 0.06)
        clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
        e.caller_audio(FRAME, RATE)
        e.voice_ended()
        committed = take(e.endpoint_scored(e.score_in_flight, True, 0.99), CommitCallerTurn)[0]

        assert committed.started_at == pytest.approx(began)
        assert (committed.started_at >= 10.0) is (began == 10.1)
        assert committed.vad_closed_at == clock()
        assert e.committed_at == clock()
        if committed.provisional:
            assert take(e.confirm_provisional_turn(), ConfirmCallerTurn)[0].spoke_at == notified_at

    e = engine()
    e.state = CallerTurnState.SPEAKING
    e.voice_ended()
    committed = take(e.endpoint_scored(e.score_in_flight, True, 0.99), CommitCallerTurn)[0]
    assert committed.started_at is None


@pytest.mark.parametrize("echo_free", [False, True])
@pytest.mark.parametrize("completed", [False, True])
def test_idle_input_never_reaches_the_provider_but_the_next_onset_keeps_its_prefix(echo_free, completed):
    e = engine(echo_free_input=echo_free)
    if completed:
        e.reply_started()
        e.reply_finished()
    frames = [index.to_bytes(2, "little") * 160 for index in range(MANUAL_MIC_BUFFER_FRAMES + 10)]
    for frame in frames:
        assert take(e.caller_audio(frame, RATE), ForwardCallerAudio) == []
    started = e.voice_started()
    forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]
    onset = MANUAL_SPEECH_LOOKBACK_MS // 20
    kept = RECOGNITION_PREFIX_MS // 20
    audio = [*take(started, ForwardCallerAudio), forwarded]
    assert tuple(frame for intent in audio for frame in intent.frames) == (*frames[-kept:], FRAME)
    assert sum(intent.speech_frames for intent in audio) == onset + 1
    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


@pytest.mark.parametrize("awaiting_reply", [False, True])
def test_only_speech_and_onset_lookback_fund_transcription(awaiting_reply):
    e = engine()
    if awaiting_reply:
        e.reply_started()
    for _ in range(100):
        assert all(intent.speech_frames == 0 for intent in take(e.caller_audio(FRAME, RATE), ForwardCallerAudio))
    started = e.voice_started()
    forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]

    audio = [*take(started, ForwardCallerAudio), forwarded]
    assert sum(intent.speech_frames for intent in audio) == 17
    assert sum(len(intent.frames) for intent in audio) == (17 if awaiting_reply else 101)
    replay = CallerReplay(30)
    for intent in audio:
        replay.forwarded(intent.frames, intent.rate, intent.speech_frames)
    replay.committed(False, e.clock())
    assert replay.settled(None).consumed_speech_seconds == pytest.approx(0.34)
    e.voice_ended()
    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].speech_frames == 0


def test_onset_lookback_bounds_large_transport_chunks_without_losing_their_tail():
    e = engine()
    audio = bytes(range(256)) * 200
    assert take(e.caller_audio(audio, RATE), ForwardCallerAudio) == []
    started = e.voice_started()

    forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]

    admitted = [*take(started, ForwardCallerAudio), forwarded]
    assert b"".join(frame for intent in admitted for frame in intent.frames) == (
        audio[-RATE * RECOGNITION_PREFIX_MS // 1000 * 2 :] + FRAME
    )
    replay = CallerReplay(30)
    for intent in admitted:
        replay.forwarded(intent.frames, intent.rate, intent.speech_frames)
    replay.committed(False, e.clock())
    assert replay.settled(None).consumed_speech_seconds == pytest.approx(0.34)


def test_quiet_listening_prefix_survives_a_pause_without_funding_idle_speech():
    for echo_free, chunk_ms in product((False, True), (20, 400)):
        clock = FakeClock()
        e = engine(clock, echo_free_input=echo_free)
        prefix = [b"\x01\x00" * 160, b"\x02\x00" * 160]
        silence = [bytes(RATE * chunk_ms // 1000 * 2)] * (1200 // chunk_ms)
        onset = [b"\x03\x00" * 160] * 3
        frames = [*prefix, *silence, *onset]
        for frame in frames:
            assert take(e.caller_audio(frame, RATE), ForwardCallerAudio) == []
            clock.advance_ms(len(frame) / (RATE * 2) * 1000)

        started = e.voice_started()
        audio = [*take(started, ForwardCallerAudio), *take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)]

        assert take(started, NotifyCallerSpeaking) == [NotifyCallerSpeaking(True)]
        assert b"".join(frame for intent in audio for frame in intent.frames) == b"".join([*frames, FRAME])
        sent_seconds = sum(len(frame) for intent in audio for frame in intent.frames) / (RATE * 2)
        replay = CallerReplay(30)
        for intent in audio:
            replay.forwarded(intent.frames, intent.rate, intent.speech_frames)
        replay.committed(False, clock())
        credited_seconds = replay.settled(None).consumed_speech_seconds
        assert sent_seconds == pytest.approx(1.32)
        assert credited_seconds == pytest.approx((MANUAL_SPEECH_LOOKBACK_MS + 20) / 1000)
        assert sent_seconds - credited_seconds == pytest.approx(0.98)
        assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


def test_quiet_listening_prefix_expires_and_cannot_cross_playback_or_session_boundaries():
    for echo_free, boundary in product(
        (False, True),
        ("expired", "self_speech_started", "playout_started", "session_replaced"),
    ):
        clock = FakeClock()
        e = engine(clock, echo_free_input=echo_free)
        prefix = b"\x01\x00" * 160
        e.caller_audio(prefix, RATE)
        for _ in range(60):
            clock.advance_ms(20)
            assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio) == []
        if boundary == "expired":
            clock.advance_ms(RECOGNITION_PREFIX_MS + 1)
            expected = (*([FRAME] * (MANUAL_SPEECH_LOOKBACK_MS // 20)), FRAME)
        else:
            getattr(e, boundary)()
            if boundary == "self_speech_started":
                e.self_speech_finished()
            if boundary == "playout_started":
                e.playout_finished()
            expected = (FRAME,)

        assert not take(e.voice_started(), ForwardCallerAudio)
        forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]
        assert forwarded.frames == expected
        assert prefix not in forwarded.frames
        assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


def test_playback_end_keeps_only_the_onset_tail_without_admitting_carrier_echo():
    for finished in ("self_speech_finished", "playout_finished"):
        clock = FakeClock()
        e = engine(clock, echo_free_input=False)
        getattr(e, finished.replace("finished", "started"))()
        frames = [index.to_bytes(2, "little") * 160 for index in range(1, 41)]
        for frame in frames:
            assert e.caller_audio(frame, RATE) == []
            clock.advance_ms(20)

        released = getattr(e, finished)()
        assert released == [ResetCallerVoiceSource()]
        assert e.state is CallerTurnState.LISTENING
        assert not take(released, ForwardCallerAudio)
        started = e.voice_started()
        assert not take(started, StopSelfSpeech)
        assert not take(started, ForwardCallerAudio)
        forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]
        assert forwarded.frames == (*frames[-MANUAL_SPEECH_LOOKBACK_MS // 20 :], FRAME)
        assert forwarded.speech_frames == MANUAL_SPEECH_LOOKBACK_MS // 20 + 1
        assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


def test_pending_commit_continuation_preserves_unsubmitted_audio_without_minting_speech_credit():
    for echo_free in (False, True):
        for chunk_ms in (20, 400):
            clock = FakeClock()
            e = engine(clock, echo_free_input=echo_free)
            reach_endpointing(e)
            e.endpoint_scored(e.score_in_flight, True, 0.99)
            e.reply_started()
            frames = [index.to_bytes(2, "little") * (RATE * chunk_ms // 1000) for index in range(1, 5)]
            for frame in frames:
                assert not take(e.caller_audio(frame, RATE), ForwardCallerAudio)
            clock.advance_ms(MANUAL_RESUME_AFTER_COMMIT_MS - 100)

            intents = e.voice_started()
            forwarded = take(intents, ForwardCallerAudio)[0]

            assert kinds(intents)[:2] == [NotifyCallerSpeaking, CallerResumedAfterCommit]
            assert b"".join(forwarded.frames) == b"".join(frames)
            replay = CallerReplay(30)
            replay.forwarded(forwarded.frames, RATE, forwarded.speech_frames)
            replay.committed(False, clock())
            credit = min(len(b"".join(frames)) / (RATE * 2), MANUAL_SPEECH_LOOKBACK_MS / 1000)
            assert replay.settled(None).consumed_speech_seconds == pytest.approx(credit)
            assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


def test_pending_commit_audio_cannot_survive_a_reply_session_or_own_speech_boundary():
    for boundary in ("reply_finished", "session_replaced", "self_speech_started", "playout_started"):
        clock = FakeClock()
        e = engine(clock)
        reach_endpointing(e)
        e.endpoint_scored(e.score_in_flight, True, 0.99)
        getattr(e, boundary)()
        if boundary == "self_speech_started":
            e.self_speech_finished()
        if boundary == "playout_started":
            e.playout_finished()
        e.reply_started()
        frames = [index.to_bytes(2, "little") * 160 for index in range(1, 41)]
        for frame in frames:
            e.caller_audio(frame, RATE)

        assert not take(e.voice_started(), ForwardCallerAudio)
        forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]
        assert forwarded.frames == (*frames[-MANUAL_SPEECH_LOOKBACK_MS // 20 :], FRAME)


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


def test_an_unsure_verdict_earns_the_extension_instead_of_a_cut_at_the_provider_window():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, False, 0.6)

    clock.advance_ms(CALL_VAD_SILENCE_MS)
    assert take(e.tick(), CommitCallerTurn) == []
    clock.advance_ms(CALL_VAD_SILENCE_EXTENSION_MS)
    capped = e.tick()

    assert take(capped, CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP


def test_the_cap_is_measured_from_the_start_of_trailing_silence():
    clock = FakeClock()
    e = engine(clock)
    e.caller_audio(FRAME, RATE)
    e.voice_started()

    clock.advance_ms(MANUAL_SPECULATIVE_SILENCE_MS)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.endpoint_scored(score.score_id, False, 0.6)
    clock.advance_ms(MANUAL_ENDPOINT_SILENCE_MS - MANUAL_SPECULATIVE_SILENCE_MS)
    e.voice_ended()

    clock.advance_ms(CALL_VAD_SILENCE_MS + CALL_VAD_SILENCE_EXTENSION_MS - MANUAL_ENDPOINT_SILENCE_MS - 1)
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
        e.endpoint_scored(score.score_id, False, 0.6)
        clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
        emitted = e.tick()
        if expected_rung < 2:
            scores.append(take(emitted, ScoreEndpoint)[0])

    assert len(scores) == 3
    assert take(emitted, ScoreEndpoint) == []
    assert take(emitted, CommitCallerTurn) == []
    clock.advance_ms(CALL_VAD_SILENCE_EXTENSION_MS)
    assert take(e.tick(), CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP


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

    assert started == during == resumed == []
    assert take(ended, ForwardCallerAudio)[0].frames == (FRAME, FRAME)
    assert take([*ended, *after], StopSelfSpeech) == []
    assert take([*ended, *after], NotifyCallerSpeaking) == [NotifyCallerSpeaking(False)]
    assert e.state is CallerTurnState.ENDPOINTING
    score = take(ended, ScoreEndpoint)[0]
    committed = e.endpoint_scored(score.score_id, True, 0.99)
    assert take(committed, CommitCallerTurn)[0].provisional
    assert take(committed, StopSelfSpeech) == []
    e.void_provisional_turn()
    assert e.state is CallerTurnState.LISTENING


def test_a_blip_while_our_own_reply_plays_never_guillotines_it():
    clock = FakeClock()
    e = engine(clock)
    e.playout_started()
    e.caller_audio(FRAME, RATE)

    started = e.voice_started()
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS - 20)
    during = e.caller_audio(FRAME, RATE)
    ended = e.voice_ended()

    assert started == during == []
    assert take(ended, ForwardCallerAudio)[0].frames == (FRAME, FRAME)
    assert take(ended, StopSelfSpeech) == []
    assert e.state is CallerTurnState.ENDPOINTING
    score = take(ended, ScoreEndpoint)[0]
    e.endpoint_scored(score.score_id, True, 0.99)
    assert kinds(e.confirm_provisional_turn()) == [YieldOwnSpeech, MarkSpeechStopped, ConfirmCallerTurn]


def test_a_caller_who_talks_over_our_own_reply_still_barges_in():
    clock = FakeClock()
    e = engine(clock)
    e.playout_started()

    e.voice_started()
    emitted: list = []
    while not emitted:
        clock.advance_ms(20)
        emitted = e.caller_audio(FRAME, RATE)

    assert e.state is CallerTurnState.SPEAKING


def test_a_caller_who_keeps_talking_over_our_clip_barges_in_and_keeps_their_first_syllable():
    clock = FakeClock()
    e = engine(clock)
    e.self_speech_started()
    echo = [bytes([9, 0]) * 160 for _ in range(20)]
    quiet = [bytes([8, 0]) * 160 for _ in range(13)]
    debounce = [bytes([1 + i, 0]) * 160 for i in range(3)]
    for frame in (*echo, *quiet, *debounce):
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
    assert take(emitted, ForwardCallerAudio)[0].frames == (*quiet, *debounce, *spoken)
    assert len(spoken) * 20 == MANUAL_BARGE_IN_MIN_VOICE_MS
    assert e.state is CallerTurnState.SPEAKING


def test_a_barged_in_turn_commits_like_any_other():
    clock = FakeClock()
    e = engine(clock)
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)
    started_at = clock()
    e.voice_started()
    emitted: list = []
    while not emitted:
        clock.advance_ms(20)
        emitted = e.caller_audio(FRAME, RATE)

    closed = e.voice_ended()
    score = take(closed, ScoreEndpoint)[0]
    committed = e.endpoint_scored(score.score_id, True, 0.9)

    assert take(committed, CommitCallerTurn)[0].reason is EndpointReasonEnum.MODEL
    assert take(committed, CommitCallerTurn)[0].started_at == started_at - MANUAL_SPEECH_ONSET_MS / 1000
    assert take(committed, RequestReply) == [RequestReply(False)]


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


def test_playback_ending_preserves_pending_speech_without_admitting_an_interruption():
    for finish_first, onset_started, native_first in product((False, True), repeat=3):
        clock = FakeClock()
        e = engine(clock)
        e.self_speech_started()
        e.playout_started()
        frames = [bytes([index, 0]) * 160 for index in range(1, 9)]
        emitted = []
        for frame in frames[:2]:
            emitted.extend(e.caller_audio(frame, RATE))
        if onset_started:
            started_at = clock()
            emitted.extend(e.voice_started())
            clock.advance_ms(100)
            e.self_speech_started()
            e.playout_started()
        first, last = (
            (e.playout_finished, e.self_speech_finished)
            if native_first
            else (e.self_speech_finished, e.playout_finished)
        )
        assert first() == []
        assert e.state is CallerTurnState.SELF_SPEAKING
        if finish_first:
            emitted.extend(last())
        emitted.extend(e.caller_audio(frames[2], RATE))
        if not finish_first:
            emitted.extend(last())
        if not onset_started:
            started_at = clock()
            emitted.extend(e.voice_started())
        clock.advance_ms(100)
        for frame in frames[3:]:
            emitted.extend(e.caller_audio(frame, RATE))
        assert tuple(frame for intent in take(emitted, ForwardCallerAudio) for frame in intent.frames) == tuple(frames)
        assert take(emitted, StopSelfSpeech) == []
        assert take(emitted, NotifyCallerSpeaking) == [NotifyCallerSpeaking(True)]
        assert e.state is CallerTurnState.SPEAKING
        score = take(e.voice_ended(), ScoreEndpoint)[0]
        assert score.frames == tuple(frames)
        committed = e.endpoint_scored(score.score_id, True, 0.99)
        assert len(take(committed, CommitCallerTurn)) == len(take(committed, RequestReply)) == 1
        assert take(committed, CommitCallerTurn)[0].started_at == started_at - MANUAL_SPEECH_ONSET_MS / 1000


def test_a_barge_after_a_capped_turn_restarts_the_score_ladder_at_rung_zero(monkeypatch):
    monkeypatch.setattr(CONFIG, "EOU_RUNG_THRESHOLDS", (0.5, 0.7, 0.9))
    clock = FakeClock()
    e = engine(clock)
    score = take(reach_endpointing(e), ScoreEndpoint)[0]

    for rung in range(3):
        assert score.rung == rung
        e.endpoint_scored(score.score_id, False, 0.6)
        clock.advance_ms(MANUAL_MISSED_ENDPOINT_RESCORE_MS)
        emitted = e.tick()
        if rung < 2:
            score = take(emitted, ScoreEndpoint)[0]

    clock.advance_ms(CALL_VAD_SILENCE_EXTENSION_MS)
    assert take(e.tick(), CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP
    assert e.rescores == 3

    e.self_speech_started()
    assert e.voice_started() == []
    e.self_speech_finished()
    e.voice_started()
    speculative = take(e.silence_began(), ScoreEndpoint)[0]

    assert speculative.rung == 0
    assert speculative.threshold == 0.5


def _speak_through_our_clip(e, clock):
    e.self_speech_started()
    e.voice_started()
    forwarded = e.caller_audio(FRAME, RATE)
    score = take(e.silence_began(), ScoreEndpoint)
    e.voice_ended()
    return forwarded, score


def test_on_a_carrier_leg_a_caller_heard_through_our_clip_is_forwarded_not_held():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)

    forwarded, score = _speak_through_our_clip(e, clock)

    assert take(forwarded, ForwardCallerAudio)
    assert take(forwarded, StopSelfSpeech) == []
    assert score
    assert e.state is CallerTurnState.ENDPOINTING


def test_a_turn_through_our_clip_commits_provisionally_and_asks_for_its_reply_at_once():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)

    committed = e.endpoint_scored(score[0].score_id, True, 0.99)

    assert kinds(committed) == [CommitCallerTurn, RequestReply]
    assert committed[0].provisional is True
    assert committed[1] == RequestReply(False)
    assert e.provisional_pending is True
    assert e.state is CallerTurnState.SELF_SPEAKING


def test_a_genuine_transcript_confirms_the_provisional_turn_and_yields_our_speech_without_asking_again():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)
    e.endpoint_scored(score[0].score_id, True, 0.99)

    confirmed = e.confirm_provisional_turn()

    assert kinds(confirmed) == [YieldOwnSpeech, MarkSpeechStopped, ConfirmCallerTurn]
    assert take(confirmed, ConfirmCallerTurn)[0].reason is EndpointReasonEnum.MODEL
    assert e.provisional_pending is False
    assert e.state is CallerTurnState.SELF_SPEAKING


def test_our_own_echo_voids_the_provisional_turn_and_never_costs_the_caller_a_reply():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)
    e.endpoint_scored(score[0].score_id, True, 0.99)

    assert e.void_provisional_turn() == []
    assert e.provisional_pending is False
    assert e.state is CallerTurnState.SELF_SPEAKING
    e.self_speech_finished()
    assert e.state is CallerTurnState.LISTENING


def _commit_after(e):
    e.caller_audio(FRAME, RATE)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    return e.endpoint_scored(score.score_id, True, 0.99)


def test_voice_that_began_inside_our_own_speech_is_told_apart_from_a_caller_who_moved_on():
    clock = FakeClock()
    suspect = engine(clock, echo_free_input=False)
    suspect.self_speech_started()
    suspect.voice_started()
    suspect.self_speech_finished()
    genuine = engine(clock, echo_free_input=False)
    genuine.voice_started()

    assert (suspect.voice_active, suspect.voice_through_own_speech) == (True, True)
    assert (genuine.voice_active, genuine.voice_through_own_speech) == (True, False)


def test_a_turn_that_began_through_our_clip_stays_provisional_after_the_clip_ends():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.self_speech_started()
    started_at = clock()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    clock.advance_ms(700)
    e.self_speech_finished()
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()

    committed = e.endpoint_scored(score.score_id, True, 0.99)

    assert take(committed, CommitCallerTurn)[0].provisional is True
    assert take(committed, CommitCallerTurn)[0].started_at == started_at - MANUAL_SPEECH_ONSET_MS / 1000
    assert take(committed, RequestReply) == [RequestReply(False)]
    assert e.provisional_pending is True
    e.void_provisional_turn()
    assert e.state is CallerTurnState.LISTENING


def test_an_uncommitted_carrier_utterance_keeps_its_origin_when_resuming_after_playback():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    e.voice_ended()
    assert e.playout_finished() == []
    assert e.state is CallerTurnState.ENDPOINTING

    started = e.voice_started()

    assert started == []
    assert e.state is CallerTurnState.SPEAKING
    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)
    committed = _commit_after(e)
    assert take(committed, CommitCallerTurn)[0].provisional is True
    assert take(committed, RequestReply)


def test_an_onset_after_our_playout_closed_is_a_real_turn_even_while_a_provisional_commit_awaits_its_transcript():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)
    e.endpoint_scored(score[0].score_id, True, 0.99)
    e.self_speech_finished()
    assert e.provisional_pending is True
    clock.advance_ms(MANUAL_RESUME_AFTER_COMMIT_MS + 20)

    started = e.voice_started()

    assert kinds(started) == [NotifyCallerSpeaking]
    assert e.state is CallerTurnState.SPEAKING
    assert e.provisional_pending is True
    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)
    clock.advance_ms(MANUAL_PROVISIONAL_WAIT_MS)
    assert ProvisionalTurnLapsed in kinds(e.tick())
    assert e.state is CallerTurnState.SPEAKING
    committed = _commit_after(e)
    assert take(committed, CommitCallerTurn)[0].provisional is False
    assert take(committed, RequestReply)


def test_a_suspect_onset_that_ended_inside_our_playout_stays_provisional_when_the_playout_ends():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    e.playout_finished()

    committed = e.endpoint_scored(score.score_id, True, 0.99)

    assert take(committed, CommitCallerTurn)[0].provisional is True
    assert take(committed, RequestReply) == [RequestReply(False)]


def test_a_provisional_turn_whose_transcript_never_comes_is_dropped_not_stranded():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)
    e.endpoint_scored(score[0].score_id, True, 0.99)
    e.self_speech_finished()

    clock.advance_ms(MANUAL_PROVISIONAL_WAIT_MS)
    assert kinds(e.tick()) == [ProvisionalTurnLapsed]
    assert e.provisional_pending is False
    assert e.state is CallerTurnState.LISTENING


def test_a_second_onset_while_a_provisional_turn_awaits_its_transcript_is_the_caller_s_next_turn():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)
    e.endpoint_scored(score[0].score_id, True, 0.99)

    assert e.voice_started() == []
    assert e.state is CallerTurnState.SPEAKING
    assert e.provisional_pending is True


def test_an_echo_free_leg_never_commits_provisionally():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    e.self_speech_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
    e.caller_audio(FRAME, RATE)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()

    committed = e.endpoint_scored(score.score_id, True, 0.99)

    assert take(committed, CommitCallerTurn)[0].provisional is False
    assert take(committed, RequestReply)
    assert e.provisional_pending is False


PAUSE_ORDERS = pytest.mark.parametrize(
    "vad_closes_first",
    [False, True],
    ids=["verdict-while-speaking", "verdict-in-the-pause"],
)


def _pause_mid_thought(e, clock, vad_closes_first):
    score = take(e.silence_began(), ScoreEndpoint)[0]
    if vad_closes_first:
        clock.advance_ms(MANUAL_ENDPOINT_SILENCE_MS)
        e.voice_ended()
    emitted = e.endpoint_scored(score.score_id, False, 0.2)
    e.voice_started()
    return emitted


def test_a_carrier_leg_never_cuts_its_own_clip_on_sound_alone():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.self_speech_started()
    e.voice_started()

    for _ in range(20):
        clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
        assert take(e.caller_audio(FRAME, RATE), StopSelfSpeech) == []

    assert e.state is CallerTurnState.SPEAKING
    assert e.listening_through_own_speech is True


def test_an_echo_free_leg_still_cuts_its_clip_for_a_caller_who_talks_over_it():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    e.self_speech_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)

    assert take(e.caller_audio(FRAME, RATE), StopSelfSpeech)
    assert e.state is CallerTurnState.SPEAKING


def test_a_backchannel_over_our_clip_lets_it_finish_even_on_an_echo_free_leg():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    e.self_speech_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS - 20)
    e.voice_ended()
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)

    assert take(e.caller_audio(FRAME, RATE), StopSelfSpeech) == []
    assert e.state is CallerTurnState.ENDPOINTING
    assert e.own_speech_open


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


def test_a_caller_who_stays_silent_through_our_clip_keeps_audio_withheld_until_onset():
    e = engine(echo_free_input=False, reference_voice=False)
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)

    e.self_speech_finished()

    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio) == []
    assert e.state is CallerTurnState.LISTENING
    e.voice_started()
    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME, FRAME, FRAME)


def test_audio_stays_withheld_after_a_reply_until_the_caller_speaks():
    e = engine()
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)

    held = e.caller_audio(FRAME, RATE)
    e.reply_finished()
    idle = e.caller_audio(FRAME, RATE)
    e.voice_started()
    drained = e.caller_audio(FRAME, RATE)

    assert take(held, ForwardCallerAudio) == []
    assert take(idle, ForwardCallerAudio) == []
    assert take(drained, ForwardCallerAudio)[0].frames == (FRAME, FRAME, FRAME)


def test_audio_held_during_our_own_clip_is_discarded_not_replayed_at_the_provider():
    e = engine()
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)
    e.caller_audio(FRAME, RATE)

    e.self_speech_started()
    e.self_speech_finished()
    e.voice_started()

    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME,)


def test_a_stuck_gate_cannot_grow_without_bound():
    e = engine()
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)

    for _ in range(MANUAL_MIC_BUFFER_FRAMES * 3):
        e.caller_audio(FRAME, RATE)
    e.reply_finished()
    e.voice_started()

    assert len(take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames) == MANUAL_SPEECH_LOOKBACK_MS // 20 + 1


def test_an_awaited_reply_is_not_requested_again():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)
    clock.advance_ms(1200)
    assert e.tick() == []
    assert e.state is CallerTurnState.AWAITING_REPLY


def test_a_reply_that_arrived_is_never_reasked():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, True, 0.9)
    e.reply_started()

    clock.advance_ms(1200)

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

    clock.advance_ms(40)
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

    assert e.voice_started() == []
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
    "playout_started": lambda e: e.playout_started() or [],
    "playout_finished": lambda e: e.playout_finished(),
    "genuine_transcript": lambda e: e.confirm_provisional_turn(),
    "echo_transcript": lambda e: e.void_provisional_turn(),
    "tick": lambda e: e.tick(),
}

SEQUENCES = list(product(sorted(EVENTS), repeat=3))


def violations(check, *args) -> list[tuple[str, ...]]:
    failed = []
    for sequence in SEQUENCES:
        try:
            check(sequence, *args)
        except AssertionError:
            failed.append(sequence)
    return failed


@pytest.mark.parametrize("echo_free", [True, False])
def test_a_resume_is_only_ever_blamed_on_a_commit_that_actually_happened(echo_free):
    def check(sequence, echo_free):
        clock = FakeClock()
        e = engine(clock, echo_free_input=echo_free)
        commits = 0

        for name in sequence:
            emitted = EVENTS[name](e) or []
            commits += len(take(emitted, CommitCallerTurn))
            for resumed in take(emitted, CallerResumedAfterCommit):
                assert commits > 0
                assert 0 <= resumed.after_ms <= MANUAL_RESUME_AFTER_COMMIT_MS
            clock.advance_ms(120)

    assert violations(check, echo_free) == []


@pytest.mark.parametrize("echo_free", [True, False])
def test_a_turn_can_only_ever_be_committed_out_of_the_endpointing_state(echo_free):
    def check(sequence, echo_free):
        clock = FakeClock()
        e = engine(clock, echo_free_input=echo_free)

        for name in sequence:
            before = e.state
            emitted = EVENTS[name](e) or []
            clock.advance_ms(120)
            if take(emitted, CommitCallerTurn):
                assert before is CallerTurnState.ENDPOINTING or name == "voice_ended"
                assert before is not CallerTurnState.SELF_SPEAKING
                assert before is not CallerTurnState.AWAITING_REPLY
                assert before is not CallerTurnState.LISTENING

    assert violations(check, echo_free) == []


@pytest.mark.parametrize("echo_free", [True, False])
def test_every_commit_carries_the_latency_mark_that_makes_it_observable(echo_free):
    def check(sequence, echo_free):
        e = engine(echo_free_input=echo_free)

        for name in sequence:
            emitted = EVENTS[name](e) or []
            if take(emitted, CommitCallerTurn):
                assert kinds(emitted).index(MarkSpeechStopped) < kinds(emitted).index(CommitCallerTurn)

    assert violations(check, echo_free) == []


@pytest.mark.parametrize("echo_free", [True, False])
def test_no_event_sequence_commits_the_same_turn_twice(echo_free):
    def check(sequence, echo_free):
        e = engine(echo_free_input=echo_free)
        commits = 0

        for name in sequence:
            emitted = EVENTS[name](e) or []
            if name == "voice_ended" and e.state is CallerTurnState.ENDPOINTING:
                commits = 0
            commits += len(take(emitted, CommitCallerTurn))
            assert commits <= 1

    assert violations(check, echo_free) == []


def assert_one_reply_per_commit_and_none_at_confirmation(emitted):
    commits = take(emitted, CommitCallerTurn)
    replies = take(emitted, RequestReply)
    if commits:
        assert len(replies) == 1
        if commits[0].provisional:
            assert take(emitted, StopSelfSpeech) == []
    if take(emitted, ConfirmCallerTurn):
        assert replies == []
    if not commits:
        assert replies == []


@pytest.mark.parametrize("echo_free", [True, False])
def test_a_reply_is_requested_exactly_once_per_commit_and_never_again_at_its_confirmation(echo_free):
    def check(sequence, echo_free):
        e = engine(echo_free_input=echo_free)

        for name in sequence:
            emitted = EVENTS[name](e) or []
            assert_one_reply_per_commit_and_none_at_confirmation(emitted)

    assert violations(check, echo_free) == []


def test_on_a_carrier_leg_a_turn_begun_through_our_playout_asks_once_whatever_follows():
    def check(sequence):
        clock = FakeClock()
        e = engine(clock, echo_free_input=False)
        e.playout_started()
        e.voice_started()
        e.caller_audio(FRAME, RATE)

        for name in sequence:
            assert_one_reply_per_commit_and_none_at_confirmation(EVENTS[name](e) or [])
            clock.advance_ms(120)

    assert violations(check) == []


@pytest.mark.parametrize("echo_free", [True, False])
def test_forwarded_audio_was_received_and_is_never_replayed_twice(echo_free):
    def check(sequence, echo_free):
        e = engine(echo_free_input=echo_free)
        received = forwarded = 0

        for name in sequence:
            received += name == "audio"
            emitted = EVENTS[name](e) or []
            audio = take(emitted, ForwardCallerAudio)
            forwarded += sum(len(intent.frames) for intent in audio)
            assert forwarded <= received
            if name not in {"audio", "self_speech_finished", "playout_finished", "voice_ended", "voice_started"}:
                assert take(emitted, ForwardCallerAudio) == []

    assert violations(check, echo_free) == []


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


def _speak_a_turn(e, clock):
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
    e.caller_audio(FRAME, RATE)
    e.silence_began()
    e.voice_ended()
    return e.endpoint_scored(e.score_in_flight, True, 0.99)


def test_an_onset_inside_our_playout_on_a_carrier_leg_is_provisional_and_cuts_nothing():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    assert e.state is CallerTurnState.SELF_SPEAKING
    frames = [bytes([index, 0]) * 160 for index in range(1, 21)]
    for frame in frames:
        assert e.caller_audio(frame, RATE) == []

    started = e.voice_started()
    assert kinds(started) == [ForwardCallerAudio]
    assert e.state is CallerTurnState.SPEAKING
    forwarded = take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0]
    assert (*started[0].frames, *forwarded.frames) == (*frames, FRAME)
    assert started[0].speech_frames + forwarded.speech_frames == 17
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
    e.caller_audio(FRAME, RATE)
    e.silence_began()
    e.voice_ended()
    committed = e.endpoint_scored(e.score_in_flight, True, 0.99)

    assert take(committed, CommitCallerTurn)[0].provisional is True
    assert take(committed, RequestReply) == [RequestReply(False)]
    assert take(committed, MarkSpeechStopped) == []
    assert take(committed, NotifyCallerSpeaking) == []
    assert take(committed, StopSelfSpeech) == []
    assert e.provisional_pending is True


def test_our_reply_on_an_echo_free_leg_is_barge_able_but_never_by_a_blip():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    e.reply_started()
    e.playout_started()
    assert e.state is CallerTurnState.SELF_SPEAKING

    blip = e.voice_started()
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS - 20)
    during = e.caller_audio(FRAME, RATE)

    assert blip == during == []
    assert e.state is CallerTurnState.SELF_SPEAKING

    emitted: list = []
    while not emitted:
        clock.advance_ms(20)
        emitted = e.caller_audio(FRAME, RATE)

    assert e.state is CallerTurnState.SPEAKING
    assert take(emitted, NotifyCallerSpeaking)[0].speaking is True


def test_a_confirmed_turn_yields_our_speech_and_marks_the_stop_without_touching_the_reply_in_flight():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    committed = _speak_a_turn(e, clock)
    assert e.provisional_pending
    assert take(committed, RequestReply) == [RequestReply(False)]
    e.reply_started()

    confirmed = e.confirm_provisional_turn()

    assert kinds(confirmed) == [YieldOwnSpeech, MarkSpeechStopped, ConfirmCallerTurn]
    assert take(confirmed, MarkSpeechStopped)[0].at == e.vad_closed_at
    assert e.state is CallerTurnState.SELF_SPEAKING
    clock.advance_ms(1200)
    assert take(e.caller_audio(FRAME, RATE), RequestReply) == []
    assert e.playout_finished() == [ResetCallerVoiceSource()]
    assert e.state is CallerTurnState.LISTENING


def test_a_turn_confirmed_after_our_speech_ended_awaits_the_reply_it_already_asked_for():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.self_speech_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    e.self_speech_finished()
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    committed = e.endpoint_scored(score.score_id, True, 0.99)
    assert take(committed, RequestReply) == [RequestReply(False)]

    confirmed = e.confirm_provisional_turn()

    assert kinds(confirmed) == [MarkSpeechStopped, ConfirmCallerTurn]
    assert e.state is CallerTurnState.AWAITING_REPLY
    clock.advance_ms(1200)
    assert take(e.caller_audio(FRAME, RATE), RequestReply) == []


def test_a_reply_that_started_before_the_confirmation_is_never_asked_for_again():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.self_speech_started()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    e.self_speech_finished()
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    e.endpoint_scored(score.score_id, True, 0.99)
    e.reply_started()

    e.confirm_provisional_turn()

    clock.advance_ms(1200)
    assert take(e.caller_audio(FRAME, RATE), RequestReply) == []


def test_a_confirmed_talk_over_remembers_when_the_caller_began_not_when_it_was_confirmed():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    began = clock()
    e.voice_started()
    clock.advance_ms(1500)
    committed = take(_speak_a_turn(e, clock), CommitCallerTurn)[0]
    clock.advance_ms(700)

    confirmed = take(e.confirm_provisional_turn(), ConfirmCallerTurn)[0]

    assert confirmed.spoke_at == began
    assert committed.started_at == began - MANUAL_SPEECH_ONSET_MS / 1000


def test_retracting_a_provisional_turn_whose_reply_started_frees_the_engine():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    _speak_a_turn(e, clock)
    e.playout_finished()
    e.reply_started()
    assert e.state is CallerTurnState.AWAITING_REPLY

    assert e.void_provisional_turn() == []

    assert e.state is CallerTurnState.LISTENING
    assert take(e.voice_started(), NotifyCallerSpeaking)[0].speaking is True


@pytest.mark.parametrize("settlement", ["confirm", "void", "lapse"])
def test_an_unresolved_commit_cannot_be_overwritten_by_the_next_turn(settlement):
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    _speak_a_turn(e, clock)
    assert e.provisional_pending
    old_stop = e.vad_closed_at
    clock.advance_ms(250)
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    assert e.silence_began() == []
    emitted = e.voice_ended()
    assert take(emitted, CommitCallerTurn) == []
    assert take(emitted, ScoreEndpoint) == []
    assert e.vad_closed_at > old_stop
    clock.advance_ms(CALL_VAD_SILENCE_MS)
    assert e.tick() == []
    if settlement == "confirm":
        resolved = e.confirm_provisional_turn()
        assert take(resolved, ConfirmCallerTurn)
        assert not take(resolved, MarkSpeechStopped)
        assert not take(resolved, RequestReply)
    elif settlement == "void":
        e.void_provisional_turn()
    else:
        clock.advance_ms(MANUAL_PROVISIONAL_WAIT_MS)
        assert take(e.tick(), ProvisionalTurnLapsed)
    assert e.state is CallerTurnState.ENDPOINTING
    committed = take(e.tick(), CommitCallerTurn)
    assert len(committed) == 1
    assert committed[0].vad_closed_at > old_stop
    assert committed[0].provisional


@pytest.mark.parametrize("reply_done", [False, True])
def test_confirming_a_turn_cannot_make_the_remaining_playout_echo_authoritative(reply_done):
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    _speak_a_turn(e, clock)
    e.confirm_provisional_turn()
    if reply_done:
        e.reply_finished()

    assert e.own_speech_open
    assert not take(e.voice_started(), NotifyCallerSpeaking)
    e.voice_ended()
    assert not take(e.voice_started(), NotifyCallerSpeaking)
    committed = take(_speak_a_turn(e, clock), CommitCallerTurn)
    assert len(committed) == 1 and committed[0].provisional
    e.void_provisional_turn()
    e.playout_finished()
    assert take(e.voice_started(), NotifyCallerSpeaking)[0].speaking is True


def test_confirming_the_previous_turn_does_not_end_current_speech():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    _speak_a_turn(e, clock)
    e.playout_finished()
    e.voice_started()

    resolved = e.confirm_provisional_turn()

    assert e.state is CallerTurnState.SPEAKING
    assert [n.speaking for n in take(resolved, NotifyCallerSpeaking)] == [True]
    assert not take(resolved, RequestReply)
    assert not take(resolved, MarkSpeechStopped)


def test_a_genuine_onset_while_a_provisional_turn_is_pending_opens_a_new_turn_that_the_void_leaves_alone():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    _speak_a_turn(e, clock)
    assert e.state is CallerTurnState.SELF_SPEAKING and e.provisional_pending

    assert e.voice_started() == []
    assert e.state is CallerTurnState.SPEAKING
    assert e.void_provisional_turn() == []
    assert e.state is CallerTurnState.SPEAKING
    assert e.provisional_pending is False

    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
    e.caller_audio(FRAME, RATE)
    e.silence_began()
    e.voice_ended()
    committed = e.endpoint_scored(e.score_in_flight, True, 0.99)
    assert take(committed, CommitCallerTurn)[0].provisional is True


def test_the_end_of_our_playout_never_drops_an_open_turn():
    clock = FakeClock()
    e2 = engine(clock, echo_free_input=False)
    e2.playout_started()
    e2.voice_started()
    e2.caller_audio(FRAME, RATE)
    e2.silence_began()
    e2.voice_ended()
    score = e2.score_in_flight
    assert e2.playout_finished() == []
    assert e2.state is CallerTurnState.ENDPOINTING
    assert e2.score_in_flight == score


def test_a_clip_that_ends_while_the_line_still_plays_our_backlog_stays_parked_until_the_playout_ends():
    e = engine(FakeClock(), echo_free_input=False, reference_voice=False)
    e.self_speech_started()
    e.playout_started()
    assert e.self_speech_finished() == []
    assert e.state is CallerTurnState.SELF_SPEAKING
    assert e.playout_finished() == [ResetCallerVoiceSource()]
    assert e.state is CallerTurnState.LISTENING


def test_a_turn_already_open_when_our_playout_starts_stays_the_caller_s_and_is_answered():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    e.playout_started()
    assert e.state is CallerTurnState.SPEAKING
    clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS)
    e.caller_audio(FRAME, RATE)
    e.silence_began()
    e.voice_ended()

    committed = e.endpoint_scored(e.score_in_flight, True, 0.99)

    assert take(committed, CommitCallerTurn)[0].provisional is False
    assert take(committed, RequestReply)


def test_on_a_carrier_leg_endpointing_is_only_ever_left_by_an_onset_or_a_commit():
    def check(sequence):
        clock = FakeClock()
        e = engine(clock, echo_free_input=False)

        for name in sequence:
            before = e.state
            emitted = EVENTS[name](e) or []
            if before is CallerTurnState.ENDPOINTING and name != "voice_started":
                assert e.state is CallerTurnState.ENDPOINTING or take(emitted, CommitCallerTurn)
            clock.advance_ms(120)

    assert violations(check) == []


def test_the_end_of_our_playout_frees_the_engine_even_while_an_echo_turn_awaits_its_transcript():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    _speak_a_turn(e, clock)
    assert e.provisional_pending

    assert e.playout_finished() == [ResetCallerVoiceSource()]

    assert e.state is CallerTurnState.LISTENING
    assert e.provisional_pending
    emitted = e.voice_started()
    assert take(emitted, NotifyCallerSpeaking)[0].speaking is True
    assert e.state is CallerTurnState.SPEAKING


def test_a_provisional_turn_that_lapses_tells_the_host_so_a_late_transcript_is_still_judged():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.playout_started()
    e.voice_started()
    _speak_a_turn(e, clock)
    e.playout_finished()

    clock.advance_ms(MANUAL_PROVISIONAL_WAIT_MS)
    lapsed = e.tick()

    assert kinds(lapsed) == [ProvisionalTurnLapsed]
    assert e.provisional_pending is False
    assert e.state is CallerTurnState.LISTENING


def _pause_scored(e, clock, probability: float):
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    e.endpoint_scored(score.score_id, False, probability)


@pytest.mark.parametrize("echo_free", [True, False])
def test_a_caller_the_detector_is_sure_has_not_finished_waits_one_extra_provider_window(echo_free):
    clock = FakeClock()
    e = engine(clock, echo_free_input=echo_free)
    _pause_scored(e, clock, 0.2)

    clock.advance_ms(CALL_VAD_SILENCE_MS + 50)
    assert take(e.caller_audio(FRAME, RATE), CommitCallerTurn) == []
    assert e.state is CallerTurnState.ENDPOINTING
    clock.advance_ms(CALL_VAD_SILENCE_EXTENSION_MS)

    committed = take(e.caller_audio(FRAME, RATE), CommitCallerTurn)
    assert committed and committed[0].reason is EndpointReasonEnum.CAP


@pytest.mark.parametrize("echo_free", [True, False])
def test_a_pause_the_detector_is_unsure_about_commits_only_at_the_extended_window(echo_free):
    clock = FakeClock()
    e = engine(clock, echo_free_input=echo_free)
    _pause_scored(e, clock, eou_rung_thresholds()[-1] - 0.05)

    clock.advance_ms(CALL_VAD_SILENCE_MS + 50)
    assert take(e.caller_audio(FRAME, RATE), CommitCallerTurn) == []
    clock.advance_ms(CALL_VAD_SILENCE_EXTENSION_MS)

    committed = take(e.caller_audio(FRAME, RATE), CommitCallerTurn)
    assert committed and committed[0].reason is EndpointReasonEnum.CAP


@pytest.mark.parametrize("echo_free", [True, False])
def test_a_verdict_at_the_last_rung_is_complete_and_the_cap_never_stretches_for_it(echo_free):
    clock = FakeClock()
    e = engine(clock, echo_free_input=echo_free)
    _pause_scored(e, clock, CONFIG.EOU_RUNG_THRESHOLDS[-1])

    assert e.cap_at == e._cap_at


def _unsure_pause_after_speaking_over_our_clip(clock: FakeClock, echo_free: bool) -> CallerTurnEngine:
    e = engine(clock, echo_free_input=echo_free)
    e.self_speech_started()
    e.caller_audio(FRAME, RATE)
    e.voice_started()
    if echo_free:
        clock.advance_ms(MANUAL_BARGE_IN_MIN_VOICE_MS + 10)
        e.caller_audio(FRAME, RATE)
    clock.advance_ms(MANUAL_SPECULATIVE_SILENCE_MS)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    e.endpoint_scored(score.score_id, False, 0.6)
    return e


def test_a_talk_over_on_the_echoing_leg_never_waits_the_extension():
    clock = FakeClock()
    e = _unsure_pause_after_speaking_over_our_clip(clock, echo_free=False)

    assert e.cap_at == e._cap_at


def test_a_confirmed_barge_on_the_echo_free_leg_keeps_the_extension():
    clock = FakeClock()
    e = _unsure_pause_after_speaking_over_our_clip(clock, echo_free=True)

    assert e.cap_at == e._cap_at + CALL_VAD_SILENCE_EXTENSION_MS / 1000


def test_a_resume_within_the_extension_after_a_cap_is_the_same_turn():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    _pause_scored(e, clock, 0.2)
    clock.advance_ms(CALL_VAD_SILENCE_MS + CALL_VAD_SILENCE_EXTENSION_MS + 50)
    assert take(e.caller_audio(FRAME, RATE), CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP

    clock.advance_ms(MANUAL_RESUME_AFTER_COMMIT_MS + 200)
    resumed = take(e.voice_started(), CallerResumedAfterCommit)

    assert len(resumed) == 1
    assert resumed[0].reason is EndpointReasonEnum.CAP
    assert resumed[0].after_ms == pytest.approx(MANUAL_RESUME_AFTER_COMMIT_MS + 200)


def test_a_resume_after_the_extension_following_a_cap_is_a_new_turn():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    _pause_scored(e, clock, 0.2)
    clock.advance_ms(CALL_VAD_SILENCE_MS + CALL_VAD_SILENCE_EXTENSION_MS + 50)
    assert take(e.caller_audio(FRAME, RATE), CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP

    clock.advance_ms(CALL_VAD_SILENCE_EXTENSION_MS + 1)

    assert take(e.voice_started(), CallerResumedAfterCommit) == []


def test_a_resume_forgets_the_last_verdict_so_the_next_pause_starts_from_the_plain_window():
    clock = FakeClock()
    e = engine(clock, echo_free_input=True, reference_voice=False)
    _pause_scored(e, clock, 0.2)
    e.voice_started()
    e.caller_audio(FRAME, RATE)

    assert e.cap_at == e._cap_at


def test_only_a_cap_marks_endpoint_uncertainty():
    clock = FakeClock()
    e = engine(clock)
    reach_endpointing(e)
    e.endpoint_scored(e.score_in_flight, False, 0.6)

    clock.advance_ms(CALL_VAD_SILENCE_MS + CALL_VAD_SILENCE_EXTENSION_MS)
    capped = e.tick()

    assert take(capped, CommitCallerTurn)[0].reason is EndpointReasonEnum.CAP
    assert take(capped, RequestReply)[0].endpoint_uncertain is True


def test_a_turn_the_detector_ended_is_answered_as_a_whole_thought():
    e = engine()
    reach_endpointing(e)
    scored = e.endpoint_scored(e.score_in_flight, True, 0.88)

    assert take(scored, CommitCallerTurn)[0].reason is not EndpointReasonEnum.CAP
    assert take(scored, RequestReply)[0].endpoint_uncertain is False


def test_a_replaced_session_frees_a_turn_that_awaited_the_old_session_s_reply():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    e.endpoint_scored(score.score_id, True, 0.99)
    assert e.state is CallerTurnState.AWAITING_REPLY

    e.session_replaced()

    assert e.state is CallerTurnState.LISTENING
    clock.advance_ms(800)
    emitted = e.caller_audio(FRAME, RATE)
    assert take(emitted, RequestReply) == []
    assert take(emitted, ForwardCallerAudio) == []
    e.voice_started()
    assert take(e.caller_audio(FRAME, RATE), ForwardCallerAudio)[0].frames == (FRAME, FRAME)


def test_a_turn_still_being_spoken_survives_a_replaced_session_and_commits_afterwards():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    started_at = clock()
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    clock.advance_ms(700)

    e.session_replaced()

    assert e.state is CallerTurnState.SPEAKING
    score = take(e.silence_began(), ScoreEndpoint)[0]
    e.voice_ended()
    committed = e.endpoint_scored(score.score_id, True, 0.99)
    assert take(committed, CommitCallerTurn)[0].provisional is False
    assert take(committed, CommitCallerTurn)[0].started_at == started_at - MANUAL_SPEECH_ONSET_MS / 1000
    assert take(committed, RequestReply) == [RequestReply(False)]


def test_a_score_lost_with_the_old_session_is_asked_for_again_and_the_stale_one_ignored():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    e.voice_started()
    e.caller_audio(FRAME, RATE)
    e.voice_ended()
    lost = e.score_in_flight
    assert lost is not None

    e.session_replaced()

    rescored = take(e.tick(), ScoreEndpoint)
    assert [score.score_id for score in rescored] == [lost + 1]
    assert e.endpoint_scored(lost, True, 0.99) == []


def test_a_provisional_turn_gets_a_fresh_wait_in_the_new_session():
    clock = FakeClock()
    e = engine(clock, echo_free_input=False)
    _, score = _speak_through_our_clip(e, clock)
    e.endpoint_scored(score[0].score_id, True, 0.99)
    clock.advance_ms(MANUAL_PROVISIONAL_WAIT_MS - 100)

    e.session_replaced()

    clock.advance_ms(200)
    assert take(e.tick(), ProvisionalTurnLapsed) == []
    assert e.provisional_pending
    clock.advance_ms(MANUAL_PROVISIONAL_WAIT_MS)
    assert take(e.tick(), ProvisionalTurnLapsed)


def test_acoustic_yield_keeps_the_input_provisional_through_playback_end_and_reconnect():
    for clip, reconnect, finish_before_audio in product((False, True), repeat=3):
        clock = FakeClock()
        e = engine(clock, echo_free_input=False, reference_voice=True)
        if clip:
            e.self_speech_started()
        else:
            e.playout_started()
        pcm = b"\x01\x20" * 160
        frames = [index.to_bytes(2, "little") * 160 for index in range(120)]
        for frame in frames:
            assert e.caller_audio(frame, RATE) == []
            clock.advance_ms(20)
        started = e.voice_started()
        if finish_before_audio:
            assert (e.self_speech_finished() if clip else e.playout_finished()) == []
        assert take(started, YieldOwnSpeech) == [YieldOwnSpeech()]
        forwarded = [*take(started, ForwardCallerAudio), *take(e.caller_audio(pcm, RATE), ForwardCallerAudio)]
        assert tuple(frame for intent in forwarded for frame in intent.frames) == (*frames[-100:], pcm)
        assert sum(intent.speech_frames for intent in forwarded) == MANUAL_SPEECH_LOOKBACK_MS // 20 + 1
        assert e.voice_started() == []
        if reconnect:
            e.session_replaced()
        assert (e.self_speech_finished() if clip else e.playout_finished()) == []
        assert e.voice_through_own_speech
        e.voice_ended()
        e.voice_started()
        assert e.voice_through_own_speech
        assert not e.echo_free_input
        intents = e.caller_audio(pcm, RATE)
        assert any(isinstance(i, ForwardCallerAudio) and pcm in i.frames for i in intents)
        assert not any(isinstance(i, (NotifyCallerSpeaking, RequestReply)) for i in intents)
        committed = e._commit(EndpointReasonEnum.CAP, 1.0)
        assert next(i for i in committed if isinstance(i, CommitCallerTurn)).provisional
        assert e.provisional_pending
        assert e.void_provisional_turn() == []
