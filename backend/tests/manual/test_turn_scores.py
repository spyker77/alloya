from tests.manual._turn_scores import (
    VERDICT_SEVERITY,
    grade,
    latency_series,
    replied,
    rescued_turns,
    score_barge_overlap,
    score_injected_barge,
    score_kb_reply_latency,
    score_pause_audible,
    score_response_latency,
)

TWO_TURNS = {"a0.speech_end": 0.5, "a1.speech_end": 5.0}


def test_pause_scoring_reads_audio_inside_the_gap_and_needs_a_reply_to_judge():
    assert score_pause_audible([(0.3, "audio")], 0.2, 1.0) is True
    assert score_pause_audible([(1.5, "audio")], 0.2, 1.0) is False
    assert score_pause_audible([(1.5, "audio")], 1.0, 3.0) is True
    assert score_pause_audible([(5.0, "audio")], 1.0, 3.0) is False
    assert score_pause_audible([(0.5, "audio")], 1.0, 3.0) is None
    assert score_pause_audible([(1.5, "user_off"), (5.0, "audio")], 1.0, 3.0) is False


def test_barge_overlap_ends_at_the_first_drop_or_the_end_of_the_buffer():
    assert score_barge_overlap([(1.9, "user_on")], 0.4, 5.0) == 1500
    assert score_barge_overlap([], 0.4, 5.0) == 4600
    assert score_barge_overlap([(1.9, "user_on")], 0.4, 0.2) is None
    assert score_barge_overlap([(1.9, "queue_drop")], 0.4, 5.0) == 1500


def test_injected_barge_measures_this_clip_only_and_names_what_stopped_it():
    assert score_injected_barge([(t / 10, "^injected") for t in range(0, 26)], 0.4)[0] == 2100
    assert score_injected_barge([(0.5, "^injected"), (2.5, "^injected"), (1.2, "user_on")], 0.4)[0] == 100
    assert score_injected_barge([(0.1, "^injected")], 0.4) is None
    assert score_injected_barge([(0.5, "^injected"), (2.5, "^injected"), (1.2, "queue_drop")], 0.4) == (
        100,
        "audio-stop",
    )
    assert score_injected_barge([(t / 10, "^injected") for t in range(5, 26)] + [(1.2, "user_on")], 0.4) == (
        800,
        "guard-drop",
    )


def test_latency_series_banks_model_audio_per_turn_and_never_the_rescue_clip():
    assert score_response_latency([(3.0, "audio")], 2.0) == 1000
    assert score_response_latency([], 2.0) is None
    assert latency_series([(1.0, "audio"), (5.5, "audio")], TWO_TURNS) == [500, 500]
    assert latency_series([(5.5, "audio")], TWO_TURNS) == [500]
    assert latency_series([(6.0, "audio"), (1.2, "audio")], {"a0.speech_end": 1.0}) == [200]
    assert latency_series([], TWO_TURNS) == []
    injected = [(1.0, "audio"), (1.0, "^injected"), (5.5, "audio")]
    assert latency_series(injected, TWO_TURNS) == [500]
    assert rescued_turns(injected, TWO_TURNS) == 1
    assert rescued_turns([(1.0, "audio"), (5.5, "audio")], TWO_TURNS) == 0


def test_kb_reply_latency_is_the_longest_silence_after_the_question():
    assert score_kb_reply_latency([(1.0, "audio"), (1.2, "tool_call"), (4.0, "audio")], 1.2) == 2800
    assert score_kb_reply_latency([], 1.2) is None


def test_replied_anchors_on_the_last_caller_turn_or_the_cut_in():
    assert replied([(3.0, "audio")], {"a0.speech_end": 2.0}) is True
    assert replied([(1.0, "audio")], {"a0.speech_end": 2.0}) is False
    assert replied([(3.0, "audio")], {"a0.barge_start": 2.0}) is True


def test_grades_cover_every_verdict_the_severity_table_knows():
    assert grade("response_latency_ms", 3500) == "FAIL"
    assert grade("pause_audible_interruption", True) == "FAIL"
    assert grade("pause_audible_interruption", None) == "NO-REPLY"
    assert grade("barge_in_overlap_ms", 600) == "PASS"
    assert grade("barge_in_overlap_ms", -200) == "NO-OVERLAP"
    assert grade("response_latency_ms", -200) == "EARLY"
    assert grade("response_latency_series", [500, 3500]) == "FAIL"
    assert grade("response_latency_series", []) == "n/a"
    for metric, value in [("response_latency_ms", 500), ("response_latency_ms", -1), ("response_latency_ms", None)]:
        assert grade(metric, value) in VERDICT_SEVERITY
    assert {"NO-OVERLAP", "EARLY", "NO-REPLY", "ERROR"} <= VERDICT_SEVERITY.keys()
