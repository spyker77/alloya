from dataclasses import replace

import numpy as np

from src.handlers.call_helpers.lines import IDLE_REENGAGE_LINE, TOOL_FILLER_LINES
from tests.manual._scripted_call import DepthResult
from tests.manual.noise_bank import check_noise_bank as bank
from tests.manual.noise_bank._line import Mark, MarkKindEnum
from tests.manual.noise_bank._mixer import FRAME_SAMPLES, RATE, CodecEnum, Utterance


def _events(*extra: dict) -> list[dict]:
    return [
        {"type": "audio", "at": 1.0, "bytes": 1920},
        {"type": "transcript", "at": 2.0, "speaker": "assistant", "text": "Здравствуйте!"},
        {"type": "audio", "at": 6.0, "bytes": 1920},
        {"type": "audio", "at": 6.04, "bytes": 1920},
        {"type": "transcript", "at": 7.5, "speaker": "assistant", "text": "Шестьдесят минут."},
        *extra,
        {"type": "call_ended", "at": 9.0, "compensations": {}, "turn_tape": [{"kind": "commit", "provisional": False}]},
    ]


SAY = Mark(MarkKindEnum.SAY, "say-1", 3.0, 5.2, 5.0)
OVERLAY = Mark(MarkKindEnum.OVERLAY, "2826-0", 10.0, 13.0, 12.5)


def _result(events: list[dict]) -> DepthResult:
    return DepthResult(arm="clean", events=events, probes=[(1, "q", True)], delivery=[(1, "q", 1, False)])


def test_the_controls_hold():
    bank.controls()


def test_a_clean_answered_turn_passes_every_row():
    checks = bank.inspect_result(_result(_events()), [SAY], 1, 0)

    assert checks["passed"]
    assert checks["details"]["turn_end_ms"] == [1000]
    assert checks["details"]["commits"] == 1


def test_a_reply_after_a_bystander_overlay_is_a_bystander_reply_and_an_extra_commit():
    for text in ("Да, слушаю вас.", "Простите, это вы мне?"):
        events = _events(
            {"type": "audio", "at": 11.0, "bytes": 1920},
            {"type": "transcript", "at": 12.0, "speaker": "assistant", "text": text},
        )
        events[-1] = {**events[-1], "turn_tape": [{"kind": "commit", "provisional": False}] * 2}

        checks = bank.inspect_result(_result(events), [SAY, OVERLAY], 1, 0)

        assert checks["details"]["bystander_replies"] == 1
        assert not checks["rows"]["no_bystander_replies"]
        assert not checks["rows"]["commits_match_speech"]


def test_idle_and_bridge_lines_are_not_bystander_replies():
    for text in (IDLE_REENGAGE_LINE, TOOL_FILLER_LINES[0]):
        events = _events(
            {"type": "audio", "at": 11.0, "bytes": 1920},
            {"type": "transcript", "at": 12.0, "speaker": "assistant", "text": text},
        )

        assert bank.inspect_result(_result(events), [SAY, OVERLAY], 1, 0)["rows"]["no_bystander_replies"]


def test_a_stop_outside_the_callers_own_speech_is_a_false_barge():
    base = _events()
    events = [*base[:3], {"type": "stop_playback", "at": 6.5}, *base[3:]]

    checks = bank.inspect_result(_result(events), [SAY], 1, 0)

    assert checks["details"]["false_barges"] == 1
    assert not checks["rows"]["no_false_barges"]
    inside = [*base[:2], {"type": "stop_playback", "at": 3.5}, *base[2:]]
    assert bank.inspect_result(_result(inside), [SAY], 1, 0)["rows"]["no_false_barges"]


def test_a_reply_beyond_the_turn_end_budget_fails_turn_ended():
    base = _events()
    late = [base[0], base[1], {"type": "audio", "at": 12.0, "bytes": 1920}, base[4], base[5]]

    checks = bank.inspect_result(_result(late), [SAY], 1, 0)

    assert checks["details"]["turn_end_ms"] == [7000]
    assert not checks["rows"]["turn_ended"]


def test_a_bystander_only_call_expects_no_commits_and_no_replies():
    quiet = [
        {"type": "audio", "at": 1.0, "bytes": 1920},
        {"type": "transcript", "at": 2.0, "speaker": "assistant", "text": "Здравствуйте!"},
        {"type": "call_ended", "at": 20.0, "compensations": {}, "turn_tape": []},
    ]
    result = DepthResult(arm="cafe_loud", events=quiet)

    checks = bank.inspect_result(result, [OVERLAY], 0, 0)

    assert checks["passed"]
    assert checks["details"]["turn_end_ms"] == []


def test_an_interrupted_answer_fails_answer_intact():
    result = replace(_result(_events()), delivery=[(1, "q", 1, True)])

    assert not bank.inspect_result(result, [SAY], 1, 0)["rows"]["answer_intact"]


def test_the_plan_alternates_condition_order_between_repeats():
    attempts = bank.plan_attempts(["question"], ["clean", "street_0"], 2)

    assert [a.id for a in attempts] == [
        "0-question-clean",
        "0-question-street_0",
        "1-question-street_0",
        "1-question-clean",
    ]
    assert bank.plan_attempts(["bystander_only"], None, 1)[0].condition == "cafe_loud"


def test_every_case_condition_exists_and_reply_triggered_overlays_follow_a_say():
    for case in bank.CASES.values():
        assert all(name in bank.CONDITIONS for name in case.conditions)
        previous = None
        for step in case.steps:
            if (
                isinstance(step, bank.Overlay | bank.LineOverlay)
                and step.trigger is bank.OverlayTriggerEnum.REPLY_STARTED
            ):
                assert isinstance(previous, bank.Say | bank.Overlay | bank.LineOverlay)
            previous = step


def test_prepared_overlays_and_says_follow_the_condition():
    t = np.arange(RATE) / RATE
    caller = (0.1 * np.sqrt(2) * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    sources = bank.Sources(
        {},
        {("2826", 0): Utterance(caller, "text", "p", "h")},
        {"Маш, ты будешь кофе?": Utterance(caller, "Маш, ты будешь кофе?", "l", "h")},
        {bank.FREE_MINUTES_QUESTION: Utterance(caller, bank.FREE_MINUTES_QUESTION, "c", "h")},
        0.1,
    )
    overlay = bank.Overlay("2826", 0, bank.OverlayTriggerEnum.NOW, 0.0, 0.5)
    line = bank.LineOverlay("Маш, ты будешь кофе?", "alena", bank.OverlayTriggerEnum.NOW, 0.0, 0.5)

    samples, label, speech_end = bank.prepared_overlay(overlay, bank.CONDITIONS["cafe_5"], sources)
    line_samples, line_label, _ = bank.prepared_overlay(line, bank.CONDITIONS["cafe_5"], sources)
    assert line_label == "line:Маш, ты будешь кофе?"
    assert len(line_samples) == RATE // 2
    say, say_end = bank.prepared_say(bank.Say(bank.QUESTION_TURN), bank.CONDITIONS["clean_wideband"], sources)

    assert label == "2826-0"
    assert len(samples) == RATE // 2
    assert 0.4 < speech_end <= 0.5
    assert np.array_equal(say, caller)
    assert abs(say_end - 1.0) < 0.01
    bed = bank.bed_for(bank.Attempt("0-q-clean", 0, "question", "clean"), sources)
    assert bed.next_frame().tolist() == [0.0] * FRAME_SAMPLES


def test_the_summary_counts_rows_and_medians_per_case_and_condition():
    runs = [
        {
            "case": "question",
            "condition": "clean",
            "status": "completed",
            "result": {"error": None},
            "checks": {
                "passed": True,
                "rows": {"probes": True, "turn_ended": True},
                "details": {
                    "turn_end_ms": [900],
                    "false_barges": 0,
                    "bystander_replies": 0,
                    "commits": 1,
                    "asides": 0,
                    "clipped_samples": 0,
                },
            },
        },
        {
            "case": "question",
            "condition": "clean",
            "status": "completed",
            "result": {"error": None},
            "checks": {
                "passed": False,
                "rows": {"probes": False, "turn_ended": True},
                "details": {
                    "turn_end_ms": [1100],
                    "false_barges": 1,
                    "bystander_replies": 0,
                    "commits": 2,
                    "asides": 0,
                    "clipped_samples": 3,
                },
            },
        },
        {"case": "question", "condition": "clean", "status": "error"},
    ]

    summary = bank.summarize(runs)

    assert summary["question/clean"] == {
        "attempts": 3,
        "completed": 2,
        "passed": 1,
        "rows": {"probes": 1, "turn_ended": 2},
        "turn_end_ms_p50": 1000,
        "false_barges": 1,
        "bystander_replies": 0,
        "commits": 3,
        "asides": 0,
        "aside_check_ins": 0,
        "resumed": 0,
        "wordless": 0,
        "clipped_samples": 3,
        "errors": [],
    }
    assert CodecEnum.G711 is bank.CONDITIONS["clean"].codec


def test_a_reply_long_after_a_bystander_overlay_is_not_attributed_to_it():
    late = _events(
        {"type": "audio", "at": 25.0, "bytes": 1920},
        {"type": "transcript", "at": 26.0, "speaker": "assistant", "text": "Чем ещё могу помочь?"},
    )

    checks = bank.inspect_result(_result(late), [SAY, OVERLAY], 1, 0)

    assert checks["details"]["bystander_replies"] == 0
    assert checks["rows"]["no_bystander_replies"]
