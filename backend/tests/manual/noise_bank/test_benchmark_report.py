import json

import pytest

from tests.manual.noise_bank import benchmark_report as report
from tests.manual.noise_bank._line import MarkKindEnum

NO_REPLY = "turn 2: no reply within QA budget"
NEVER_QUIET = "turn 4: playback did not settle within QA budget"


def _row(
    arm: str,
    case: str,
    condition: str,
    repeat: int,
    reply_ms: int | None,
    bystander_replies: int | None,
    error: str | None,
    **rows: bool,
) -> dict:
    marks = []
    if bystander_replies is not None:
        marks.append({"kind": MarkKindEnum.OVERLAY.value, "start": 1.0})
    if reply_ms is not None:
        marks.append({"kind": MarkKindEnum.SAY.value, "start": 2.0})
    checks = {
        "terminal": error is None,
        "probes": reply_ms is None or reply_ms >= 0,
        "no_inventions": True,
        "turn_ended": reply_ms is None or reply_ms >= 0,
        "no_false_barges": True,
        "no_leaked_audio": True,
        "no_bystander_replies": not bystander_replies,
    }
    return {
        "id": f"{repeat}-{case}-{condition}",
        "repeat": repeat,
        "case": case,
        "condition": condition,
        "arm": arm,
        "status": "completed",
        "result": {"error": error},
        "run": {"says": 0 if reply_ms is None else 1, "marks": marks},
        "checks": {
            "rows": {**checks, **rows},
            "details": {
                "turn_end_ms": [] if reply_ms is None else [reply_ms],
                "bystander_replies": bystander_replies or 0,
            },
        },
        "cost_details": {},
    }


@pytest.mark.parametrize(
    ("hits", "total", "low", "high"),
    [(0, 0, 0.0, 1.0), (20, 20, 0.8389, 1.0), (10, 20, 0.2993, 0.7007), (0, 20, 0.0, 0.1611)],
)
def test_the_interval_is_the_wilson_score_interval(hits, total, low, high):
    rate = report.wilson(hits, total)

    assert (rate.hits, rate.total) == (hits, total)
    assert rate.low == pytest.approx(low, abs=1e-4)
    assert rate.high == pytest.approx(high, abs=1e-4)


def test_percentiles_interpolate_between_ranks():
    assert report.percentile([], 0.5) is None
    assert report.percentile([1000.0, 3000.0], 0.5) == 2000.0
    assert report.percentile([1000.0, 2000.0, 3000.0, 4000.0, 5000.0], 0.9) == pytest.approx(4600.0)


def test_each_arm_is_scored_per_condition_and_over_all_of_them():
    runs = [
        _row("alloya", "talkover", "clean", 0, 900, None, None),
        _row("alloya", "talkover", "clean", 1, 1100, None, None),
        _row("provider_turns", "talkover", "clean", 0, -1, None, NO_REPLY),
        _row("provider_turns", "talkover", "clean", 1, 1500, None, None),
        _row("provider_turns", "bystander_only", "cafe_loud", 0, None, 2, None),
    ]

    table = report.tabulate(runs)

    assert table["alloya"]["talkover/clean"].answered == report.wilson(2, 2)
    assert table["alloya"]["talkover/clean"].reply_ms_p50 == 1000.0
    assert table["provider_turns"]["talkover/clean"].answered == report.wilson(1, 2)
    assert table["provider_turns"]["talkover/clean"].on_time == report.wilson(1, 2)
    assert table["provider_turns"]["bystander_only/cafe_loud"].answered is None
    assert table["provider_turns"]["bystander_only/cafe_loud"].no_bystander_reply == report.wilson(0, 1)
    assert table["provider_turns"][report.ALL].attempts == 3
    assert table["provider_turns"][report.ALL].errors == 0
    assert table["provider_turns"][report.ALL].answered == report.wilson(1, 2)


def test_a_call_that_never_went_quiet_counts_against_its_arm_instead_of_leaving_the_sample():
    runs = [
        _row("provider_turns", "cafe_question", "cafe_5", 0, 2100, 3, NEVER_QUIET),
        _row("provider_turns", "cafe_question", "cafe_5", 1, 2300, 0, None),
    ]

    cell = report.tabulate(runs)["provider_turns"]["cafe_question/cafe_5"]

    assert (cell.attempts, cell.errors) == (2, 0)
    assert cell.answered == report.wilson(2, 2)
    assert cell.settled == report.wilson(1, 2)
    assert cell.no_bystander_reply == report.wilson(1, 2)
    assert cell.bystander_replies_per_call == 1.5


def test_only_a_call_whose_record_never_arrived_is_left_out_as_an_error():
    runs = [
        _row("alloya", "question", "clean", 0, 800, None, None),
        _row("alloya", "question", "clean", 1, -1, None, NO_REPLY),
        _row("alloya", "question", "clean", 2, -1, None, NO_REPLY),
    ]
    runs[2]["cost_details"] = None

    cell = report.tabulate(runs)["alloya"]["question/clean"]

    assert (cell.attempts, cell.errors) == (3, 1)
    assert cell.answered == report.wilson(1, 2)
    assert cell.settled == report.wilson(1, 2)


def test_a_bystander_is_scored_in_every_call_one_spoke_in():
    runs = [
        _row("alloya", "cafe_question", "cafe_5", 0, 900, 0, None),
        _row("alloya", "bystander_only", "cafe_loud", 0, None, 2, None),
        _row("alloya", "question", "clean", 0, 800, None, None),
    ]

    overall = report.tabulate(runs)["alloya"][report.ALL]

    assert overall.no_bystander_reply == report.wilson(1, 2)
    assert overall.bystander_replies_per_call == 1.0


def test_the_report_is_written_from_every_shard_of_every_arm(tmp_path):
    for arm, shard, repeat in (("alloya", 0, 0), ("alloya", 1, 1), ("provider_turns", 0, 0)):
        runs = tmp_path / arm / f"shard-{shard}" / "runs"
        runs.mkdir(parents=True)
        row = _row(arm, "question", "clean", repeat, 800, None, None, probes=arm == "alloya")
        (runs / f"{row['id']}.json").write_text(json.dumps(row))

    written = report.write_report(tmp_path)

    text = written.read_text()
    assert "| Question answered | 2/2 (34%–100%) | 0/1 (0%–79%) |" in text
    assert "| question/clean | `provider_turns` |" in text
    assert json.loads((tmp_path / "report.json").read_text())["alloya"]["all"]["attempts"] == 2


def test_a_scenario_check_is_rated_only_in_the_cell_that_scripted_it():
    runs = [
        _row("alloya", "followup", "clean", 0, 900, None, None, ended_by_assistant=True),
        _row("alloya", "followup", "clean", 1, 950, None, None, ended_by_assistant=False),
        _row("alloya", "question", "clean", 0, 800, None, None),
    ]

    table = report.tabulate(runs)["alloya"]

    assert table["followup/clean"].scenario == {"ended_by_assistant": report.wilson(1, 2)}
    assert table["question/clean"].scenario == {}
    assert table[report.ALL].scenario == {}


def test_the_question_calls_are_broken_down_by_question_and_by_caller_voice(tmp_path):
    runs = tmp_path / "alloya" / "shard-0" / "runs"
    runs.mkdir(parents=True)
    for repeat, (question, voice, answered) in enumerate(
        (("women_cut", "jane", True), ("women_cut", "filipp", False), ("metro", "jane", True))
    ):
        row = _row("alloya", "question", "street_0", repeat, 900, None, None, probes=answered)
        row.update({"suite": "v2", "question": question, "voice": voice, "speed": 1.0})
        (runs / f"{row['id']}.json").write_text(json.dumps(row))
    followup = _row("alloya", "followup", "clean", 9, 900, None, None, ended_by_assistant=True)
    followup.update({"suite": "v2", "question": None, "voice": "zahar", "speed": 1.15})
    (runs / f"{followup['id']}.json").write_text(json.dumps(followup))

    text = report.write_report(tmp_path).read_text()

    assert "| women_cut | `alloya` | 1/2 (9%–91%) |" in text
    assert "| metro | `alloya` | 1/1 (21%–100%) |" in text
    assert "| jane ×1.0 | `alloya` | 2/2 (34%–100%) |" in text
    assert "zahar" not in text
    assert "the goodbye ended the call 1/1 (21%–100%)" in text
