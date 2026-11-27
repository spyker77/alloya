import hashlib
import io
import json
import wave
import zipfile

import pytest

from src.ai.models import VOICE_ANSWER_MODEL
from tests.e2e import _benchmark_bank as bank
from tests.manual.noise_bank import benchmark_report as report

NO_REPLY = "turn 2: no reply within QA budget"
NEVER_QUIET = "turn 4: playback did not settle within QA budget"
SELECTED_V2 = "correction/clean,correction/street_5,correction/quiet_clean,hold/clean"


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
        marks.append({"kind": "overlay", "start": 1.0})
    if reply_ms is not None:
        marks.append({"kind": "say", "start": 2.0})
    checks = {
        "terminal": error is None,
        "probes": reply_ms is None or reply_ms >= 0,
        "no_inventions": True,
        "no_wrong_facts": True,
        "heard_grounding": True,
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
        "suite": "v1",
        "evaluation": {
            "status": "recognized",
            "usage": {"submitted_bytes": 0, "completed": True},
            "cost_known": False,
        },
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


def _semantic(row: dict, turns: tuple[int, ...]) -> dict:
    recognition = row.pop("evaluation")
    row["planned_questions"] = len(turns)
    row["evaluations"] = [
        {
            **recognition,
            "turn": turn,
            "text": "Женская стрижка стоит 1500 рублей",
            "assessment": {
                "status": "assessed",
                "version": "grounded-answer-v1",
                "verdict": {
                    "heard_complete": True,
                    "heard_faithful": True,
                    "history_faithful": True,
                    "start_word": 0,
                    "end_word": 4,
                    "quote": "Женская стрижка стоит 1500 рублей",
                    "reason": "All heard and persisted claims are supported",
                },
            },
        }
        for turn in turns
    ]
    row["checks"]["details"]["useful_answer_ms"] = [
        {"turn": turn, "onset_ms": 2000.0, "completion_ms": 4000.0, "unavailable_reason": None} for turn in turns
    ]
    return row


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
    assert cell.no_bystander_reply is None
    assert cell.bystander_replies_per_call == 1.5


def test_a_call_whose_record_never_arrived_stays_in_the_planned_denominator():
    runs = [
        _row("alloya", "question", "clean", 0, 800, None, None),
        _row("alloya", "question", "clean", 1, -1, None, NO_REPLY),
        _row("alloya", "question", "clean", 2, -1, None, NO_REPLY),
    ]
    runs[2]["cost_details"] = None

    cell = report.tabulate(runs)["alloya"]["question/clean"]

    assert (cell.attempts, cell.errors) == (3, 1)
    assert cell.answered == report.wilson(1, 3)
    assert cell.settled == report.wilson(1, 3)
    assert (cell.completed, cell.failed) == (1, 2)


def test_bystander_suppression_excludes_mixed_speech_but_retains_its_diagnostic():
    runs = [
        _row("alloya", "cafe_question", "cafe_5", 0, 900, 0, None),
        _row("alloya", "bystander_only", "cafe_loud", 0, None, 2, None),
        _row("alloya", "question", "clean", 0, 800, None, None),
    ]

    overall = report.tabulate(runs)["alloya"][report.ALL]

    assert overall.no_bystander_reply == report.wilson(0, 1)
    assert overall.bystander_replies_per_call == 1.0


def test_the_report_is_written_from_every_shard_of_every_arm(tmp_path):
    for arm, shard, repeat in (("alloya", 0, 0), ("alloya", 1, 1), ("provider_turns", 0, 0)):
        runs = tmp_path / arm / f"shard-{shard}" / "runs"
        runs.mkdir(parents=True)
        row = _row(arm, "question", "clean", repeat, 800, None, None, probes=arm == "alloya")
        (runs / f"{row['id']}.json").write_text(json.dumps(row))

    written = report.write_report(tmp_path)

    text = written.read_text()
    assert "| Legacy persisted-text fact probe (not heard grounding) | 2/2 (34%–100%) | 0/1 (0%–79%) |" in text
    assert "| question/clean | `provider_turns` |" in text
    assert json.loads((tmp_path / "report.json").read_text())["alloya"]["all"]["attempts"] == 2


@pytest.mark.parametrize("scenario,check", [("followup", "ended_by_assistant"), ("hold", "hold_respected")])
def test_a_scenario_check_is_rated_only_in_the_cell_that_scripted_it(scenario, check):
    runs = [
        _row("alloya", scenario, "clean", 0, 900, None, None, **{check: True}),
        _row("alloya", scenario, "clean", 1, 950, None, None, **{check: False}),
        _row("alloya", "question", "clean", 0, 800, None, None),
    ]

    table = report.tabulate(runs)["alloya"]

    assert table[f"{scenario}/clean"].scenario == {check: report.wilson(1, 2)}
    assert table["question/clean"].scenario == {}
    assert table[report.ALL].scenario == {}
    for status in ("unstarted", "running", "failed"):
        runs[1].update(status=status, checks=None)
        table = report.tabulate(runs)["alloya"]
        assert table[f"{scenario}/clean"].scenario == {check: report.wilson(1, 2)}


def test_the_question_calls_are_broken_down_by_question_and_by_caller_voice(tmp_path):
    runs = tmp_path / "alloya" / "shard-0" / "runs"
    runs.mkdir(parents=True)
    for repeat, (question, voice, answered) in enumerate(
        (("women_cut", "jane", True), ("women_cut", "filipp", False), ("metro", "jane", True))
    ):
        row = _row("alloya", "question", "street_0", repeat, 900, None, None, probes=answered)
        row["checks"]["rows"].update({"no_wrong_facts": None, "heard_grounding": None})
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
    assert "Pattern probe" in text
    assert "not fact validation" in text


def test_keyword_success_cannot_compensate_for_a_wrong_or_invented_fact():
    runs = [
        _row("alloya", "question", "clean", 0, 800, None, None),
        _row("alloya", "question", "clean", 1, 800, None, None, no_inventions=False),
        _row("alloya", "question", "clean", 2, 800, None, None, no_wrong_facts=False),
    ]

    assert report.cell(runs).answered == report.wilson(1, 3)
    assert report.cell(runs).legacy_heard_grounded == report.wilson(1, 3)
    assert report.cell(runs).heard_grounded is None


def test_failed_unstarted_and_unfinished_attempts_never_become_success_or_zero_cost(tmp_path):
    runs = tmp_path / "alloya" / "shard-0" / "runs"
    runs.mkdir(parents=True)
    for repeat in range(42):
        row = _semantic(_row("alloya", "question", "clean", repeat, 800, None, None), (0,))
        if repeat:
            row.update(
                {
                    "status": {1: "failed", 2: "running"}.get(repeat, "unstarted"),
                    "planned_says": 1,
                    "checks": None,
                    "run": None,
                    "cost_details": None,
                    "evaluations": [],
                }
            )
        (runs / f"{row['id']}.json").write_text(json.dumps(row))

    text = report.write_report(tmp_path).read_text()
    result = json.loads((tmp_path / "report.json").read_text())["alloya"]["all"]

    assert (result["attempts"], result["completed"], result["failed"], result["unstarted"], result["unfinished"]) == (
        42,
        1,
        1,
        39,
        1,
    )
    assert result["answered"] is None
    assert result["heard_grounded"]["hits"] == 1 and result["heard_grounded"]["total"] == 42
    assert result["heard_grounding_unknown"] == 41
    assert result["cost_unavailable_calls"] == 42
    assert result["known_cost_minor"] == {}
    assert (result["useful_answer_observed_turns"], result["useful_answer_missing_turns"]) == (1, 41)
    assert "Useful-answer timing observed / planned question turns | 1 / 42" in text
    assert "not a complete call price or invoice" in text
    assert [json.loads((runs / f"{repeat}-question-clean.json").read_text())["status"] for repeat in range(3)] == [
        "completed",
        "failed",
        "running",
    ]


def test_root_plan_retains_a_missing_shard_and_all_42_identities(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "preflight_sources", lambda *args: {})
    directory = tmp_path / "pilot"
    manifest_path = report.write_plan(
        directory,
        "v1",
        "alloya",
        6,
        2,
        "",
        {
            "eou": "/models/eou.onnx",
            "speech_gate": "/models/gate.onnx",
        },
    )
    manifest = json.loads(manifest_path.read_text())
    planned = manifest["planned_attempts"]
    assert len(planned) == len({row["id"] for row in planned}) == 42
    assert [sum(row["shard"] == shard for row in planned) for shard in range(2)] == [21, 21]
    assert sum(row["planned_says"] for row in planned) == 36
    assert sum(row["planned_questions"] for row in planned) == 36
    assert all(row["status"] == "unstarted" for row in planned)
    assert manifest["runner_bounds"]["max_dial_attempts"] == 42
    assert manifest["runner_bounds"]["max_evaluation_recognitions"] == 36
    assert manifest["runner_bounds"]["max_evaluation_judgments"] == 36
    assert manifest["runner_bounds"]["judge_timeout_s"] == 60
    assert manifest["runner_bounds"]["runner_retries"] == manifest["runner_bounds"]["evaluation_retries"] == 0
    identity = manifest["identities"]["alloya"]
    assert identity["generation_model"] == VOICE_ANSWER_MODEL
    assert identity["acoustic_models"]["eou"]["path"] == "/models/eou.onnx"
    assert identity["source_sha256"]
    makefile = report.mixer.BACKEND_DIR.parent / "Makefile"
    assert identity["makefile_sha256"] == (report.mixer.sha256_of(makefile) if makefile.is_file() else None)
    assert identity["budgets_s"]["first_audio_diagnostic_threshold"] == 6
    assert identity["budgets_s"]["reply_audio_wait"] == 12

    before_start = report.tabulate(report.load_runs(directory))["alloya"][report.ALL]
    assert before_start.attempts == before_start.unstarted == 42
    assert before_start.heard_grounded == report.wilson(0, 36)
    assert before_start.heard_grounding_unknown == 36

    runs = directory / "alloya" / "shard-0" / "runs"
    runs.mkdir(parents=True)
    for attempt in planned:
        if attempt["shard"] == 0:
            row = _row(
                "alloya",
                attempt["case"],
                attempt["condition"],
                attempt["repeat"],
                800 if attempt["planned_says"] else None,
                None,
                None,
            )
            _semantic(row, (0,) if attempt["planned_questions"] else ())
            (runs / f"{row['id']}.json").write_text(json.dumps(row))

    text = report.write_report(directory).read_text()
    result = json.loads((directory / "report.json").read_text())["alloya"][report.ALL]
    assert (result["attempts"], result["completed"], result["failed"], result["unstarted"], result["unfinished"]) == (
        42,
        21,
        0,
        21,
        0,
    )
    assert result["heard_grounded"]["hits"] == 18 and result["heard_grounded"]["total"] == 36
    assert result["heard_grounding_unknown"] == 18
    assert result["cost_unavailable_calls"] == 42 and result["known_cost_minor"] == {}
    assert "| alloya / 5-question-clean | unstarted |" in text
    assert "threshold is 6 s" in text and "12 s for reply audio" in text
    assert json.loads(manifest_path.read_text()) == manifest
    observed_path = runs / "0-question-clean.json"
    observed = json.loads(observed_path.read_text())
    observed["planned_questions"] = 0
    observed_path.write_text(json.dumps(observed))
    with pytest.raises(ValueError, match="attempt question plan changed"):
        report.load_runs(directory)


@pytest.mark.parametrize(
    ("arms", "repeats", "shards", "cases"),
    [
        ("provider_turns", 6, 2, ""),
        ("alloya", 7, 2, ""),
        ("alloya", 6, 0, ""),
        ("alloya", 0, 1, ""),
        ("alloya", 6, 2, "question"),
    ],
)
def test_v1_root_plan_rejects_invalid_arms_shards_repeats_and_case_filters(tmp_path, arms, repeats, shards, cases):
    directory = tmp_path / "pilot"

    with pytest.raises(ValueError, match="invalid benchmark plan"):
        report.write_plan(
            directory,
            "v1",
            arms,
            repeats,
            shards,
            cases,
            {
                "eou": "/models/eou.onnx",
                "speech_gate": "/models/gate.onnx",
            },
        )

    assert not directory.exists()


def test_v1_root_plan_accepts_other_positive_divisible_native_benchmarks(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "preflight_sources", lambda *args: {})
    directory = tmp_path / "comparison"
    path = report.write_plan(
        directory,
        "v1",
        "alloya alice_answers",
        2,
        1,
        "",
        {
            "eou": "/models/eou.onnx",
            "speech_gate": "/models/gate.onnx",
        },
    )
    manifest = json.loads(path.read_text())

    assert len(manifest["planned_attempts"]) == manifest["runner_bounds"]["max_dial_attempts"] == 28
    assert manifest["runner_bounds"]["max_evaluation_recognitions"] == 24
    assert manifest["identities"]["alice_answers"]["generation_model"] == "aliceai-llm-flash"
    assert {row["shard"] for row in manifest["planned_attempts"]} == {0}


def test_cost_snapshots_keep_unknown_analysis_and_currencies_separate(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    row = _row("alloya", "question", "clean", 0, 800, None, None)
    row["cost_events"] = [
        {
            "category": "control_plane",
            "source": "deepseek-v4.1-flash",
            "currency": "RUB",
            "amount_minor": 12,
            "detail": {"cost_known": True, "provider_amount": 0.124},
        },
        {"category": "post_call_analysis", "currency": "USD", "amount_minor": 2, "detail": {"cost_known": True}},
        {"category": "transcript_recovery", "currency": "RUB", "amount_minor": 0, "detail": {"cost_known": False}},
        {"category": "customer_call_charge", "currency": "RUB", "amount_minor": 100, "detail": {"cost_known": True}},
    ]
    (runs / f"{row['id']}.json").write_text(json.dumps(row))
    (tmp_path / "manifest.json").write_text(
        json.dumps({"identity": {"engine": "native_cascade", "source_sha256": "abc"}})
    )

    text = report.write_report(tmp_path).read_text()
    result = json.loads((tmp_path / "report.json").read_text())["alloya"]["all"]

    assert result["known_cost_minor"] == {"RUB": 12, "USD": 2}
    assert (result["known_cost_events"], result["unknown_cost_events"], result["analysis_calls"]) == (2, 1, 1)
    assert "0.12 RUB; 0.02 USD" in text
    assert '"engine": "native_cascade"' in text and '"source_sha256": "abc"' in text
    assert "provider_amount" in json.loads((runs / f"{row['id']}.json").read_text())["cost_events"][0]["detail"]


def test_unfinished_positive_diagnostics_and_missing_fact_checks_stay_unverified():
    running = _row("alloya", "question", "clean", 0, 800, None, None)
    running["status"] = "running"
    unavailable = _row("alloya", "question", "clean", 1, 800, None, None)
    unavailable["checks"]["rows"].pop("no_wrong_facts")

    assert report.cell([running]).answered == report.wilson(0, 1)
    assert report.cell([running]).on_time == report.wilson(0, 1)
    assert report.cell([running]).settled == report.wilson(0, 1)
    assert report.cell([unavailable]).answered is None
    assert report.cell([unavailable]).legacy_heard_grounded == report.wilson(0, 1)
    assert report.cell([unavailable]).heard_grounded is None


def test_failed_receiver_recognition_is_unknown_and_its_usage_is_not_a_serving_cost():
    row = _row("alloya", "question", "clean", 0, 800, None, None)
    row["evaluation"] = {
        "status": "failed",
        "text": "1500",
        "usage": {"submitted_bytes": 16000, "completed": False},
        "cost_known": False,
        "provider_amount": None,
    }
    unknown = report.cell([row])
    row["evaluation"] = {
        "status": "recognized",
        "text": "1500",
        "usage": {"submitted_bytes": 16000, "completed": True},
        "cost_known": True,
        "provider_amount": 0.1626,
        "currency": "RUB",
    }
    recognized = report.cell([row])

    assert unknown.legacy_heard_grounded == report.wilson(0, 1)
    assert unknown.heard_grounded is recognized.heard_grounded is None
    assert (unknown.evaluation_requests, unknown.evaluation_unknown_costs) == (1, 1)
    assert recognized.legacy_heard_grounded == report.wilson(1, 1)
    assert recognized.evaluation_known_cost == {"RUB": 0.1626}
    assert recognized.known_cost_minor == {} and recognized.cost_unavailable_calls == 1


@pytest.mark.parametrize("suite", ["v1", "v2"])
def test_semantic_answers_do_not_require_lexical_or_duration_diagnostics(suite):
    row = _semantic(
        _row(
            "alloya", "question", "clean", 0, 800, None, None, probes=False, no_inventions=False, no_false_barges=False
        ),
        (0,),
    )
    row["suite"] = suite

    result = report.cell([row])

    assert result.heard_grounded == report.wilson(1, 1)
    assert result.pattern_probes == result.invention_probes == result.uncut == report.wilson(0, 1)
    assert result.answered is result.legacy_heard_grounded is None
    assert result.useful_answer_onset_ms_p50 == 2000
    assert result.useful_answer_completion_ms_p50 == 4000


def test_multi_question_timing_keeps_failed_and_missing_calls_in_the_question_plan(tmp_path):
    rows = [_semantic(_row("alloya", "followup", "clean", repeat, 100, None, None), (0, 2)) for repeat in range(4)]
    for row in rows:
        row.update({"suite": "v2", "planned_says": 4})
    rows[0]["checks"]["details"]["useful_answer_ms"][1].update({"onset_ms": 6000, "completion_ms": 10000})
    rows[1]["status"] = "failed"
    rows[1]["evaluations"].pop()
    rows[1]["checks"]["rows"].update({"heard_grounding": False, "no_wrong_facts": False})
    for row, status in zip(rows[2:], ("running", "unstarted"), strict=True):
        row.update({"status": status, "evaluations": [], "checks": None, "cost_details": None})
    runs = tmp_path / "runs"
    runs.mkdir()
    for row in rows:
        (runs / f"{row['id']}.json").write_text(json.dumps(row))
    originals = {path: path.read_bytes() for path in runs.iterdir()}

    text = report.write_report(tmp_path).read_text()
    result = json.loads((tmp_path / "report.json").read_text())["alloya"][report.ALL]

    assert result["heard_grounded"] == {
        "hits": 1,
        "total": 4,
        "low": report.wilson(1, 4).low,
        "high": report.wilson(1, 4).high,
    }
    assert result["heard_grounding_unknown"] == 3
    assert result["planned_question_turns"] == 8
    assert result["assessed_question_turns"] == result["useful_answer_observed_turns"] == 3
    assert result["useful_answer_missing_turns"] == 5
    assert result["useful_answer_onset_ms_p50"] == 2000
    assert result["useful_answer_onset_ms_p90"] == pytest.approx(5200)
    assert result["useful_answer_completion_ms_p50"] == 4000
    assert result["useful_answer_completion_ms_p90"] == pytest.approx(8800)
    assert result["reply_ms_p50"] == 100
    assert "ASR-estimated, frame-quantized receiver timing at caller-side SIP receive" in text
    assert "not physical playout or exact forced alignment" in text
    assert "timing observed / planned question turns | 3 / 8" in text
    assert "Useful-answer timing missing question turns | 5" in text
    assert all(path.read_bytes() == original for path, original in originals.items())


@pytest.mark.parametrize("claim", ["heard_complete", "heard_faithful", "history_faithful"])
def test_a_later_correct_answer_cannot_hide_an_earlier_wrong_or_incomplete_question(claim):
    row = _semantic(_row("alloya", "followup", "clean", 0, 100, None, None), (0, 1))
    row["evaluations"][0]["assessment"]["verdict"][claim] = False
    row["evaluations"][0]["assessment"]["verdict"]["reason"] = "Earlier price claim is unsupported or incomplete"

    result = report.cell([row])

    assert result.heard_grounded == report.wilson(0, 1)
    assert result.heard_grounding_unknown == 0
    assert result.assessed_question_turns == 2
    assert (result.useful_answer_observed_turns, result.useful_answer_missing_turns) == (1, 1)


@pytest.mark.parametrize("field", ["heard_grounding", "no_wrong_facts"])
def test_semantic_headline_also_requires_the_whole_history_scorer_checks(field):
    row = _semantic(_row("alloya", "question", "clean", 0, 100, None, None), (0,))
    row["checks"]["rows"][field] = False

    assert report.cell([row]).heard_grounded == report.wilson(0, 1)


@pytest.mark.parametrize(
    "mutation",
    [
        "recognition_failed",
        "recognition_incomplete",
        "assessment_failed",
        "assessment_unavailable",
        "missing_version",
        "missing_verdict",
        "duplicate_turn",
        "missing_turn",
        "empty",
    ],
)
def test_incomplete_evaluation_never_borrows_a_legacy_positive(mutation):
    row = _semantic(_row("alloya", "question", "clean", 0, 100, None, None), (0,))
    row["evaluation"] = _row("alloya", "question", "clean", 0, 100, None, None)["evaluation"]
    evaluation = row["evaluations"][0]
    match mutation:
        case "recognition_failed":
            evaluation["status"] = "failed"
        case "recognition_incomplete":
            evaluation["usage"]["completed"] = False
        case "assessment_failed":
            evaluation["assessment"]["status"] = "failed"
        case "assessment_unavailable":
            evaluation["assessment"]["status"] = "unavailable"
        case "missing_version":
            evaluation["assessment"].pop("version")
        case "missing_verdict":
            evaluation["assessment"].pop("verdict")
        case "duplicate_turn":
            row["evaluations"].append(evaluation)
        case "missing_turn":
            evaluation.pop("turn")
        case "empty":
            row["evaluations"] = []

    result = report.cell([row])

    assert result.heard_grounded == report.wilson(0, 1)
    assert result.heard_grounding_unknown == 1
    assert result.useful_answer_observed_turns == 0
    assert result.useful_answer_missing_turns == 1
    assert result.useful_answer_onset_ms_p50 is result.useful_answer_completion_ms_p90 is None


@pytest.mark.parametrize(
    "timing",
    [
        {"onset_ms": None},
        {"completion_ms": None},
        {"onset_ms": -1},
        {"onset_ms": 5000},
        {"onset_ms": "2000"},
        {"onset_ms": True},
        {"onset_ms": float("nan")},
        {"completion_ms": float("inf")},
        {"unavailable_reason": "invalid word reference/receiver frame clock"},
        {"turn": 1},
        {"turn": True},
    ],
)
def test_invalid_useful_timing_is_neither_zero_nor_first_audio(timing):
    row = _semantic(_row("alloya", "question", "clean", 0, 100, None, None), (0,))
    row["checks"]["details"]["useful_answer_ms"][0].update(timing)

    result = report.cell([row])

    assert result.heard_grounded == report.wilson(1, 1)
    assert result.reply_ms_p50 == 100
    assert result.useful_answer_observed_turns == 0
    assert result.useful_answer_missing_turns == 1
    assert result.useful_answer_onset_ms_p50 is result.useful_answer_onset_ms_p90 is None
    assert result.useful_answer_completion_ms_p50 is result.useful_answer_completion_ms_p90 is None


@pytest.mark.parametrize("boundary_ms", [0, 4000])
def test_same_received_frame_can_contain_both_answer_boundaries(boundary_ms):
    row = _semantic(_row("alloya", "question", "clean", 0, 100, None, None), (0,))
    row["checks"]["details"]["useful_answer_ms"][0].update({"onset_ms": boundary_ms, "completion_ms": boundary_ms})

    result = report.cell([row])

    assert result.useful_answer_observed_turns == 1
    assert result.useful_answer_missing_turns == 0
    assert result.useful_answer_onset_ms_p50 == result.useful_answer_completion_ms_p50 == boundary_ms


@pytest.mark.parametrize("mutation", ["absent", "duplicate", "unfinished", "missing_call"])
def test_unavailable_or_duplicate_timing_cannot_inflate_observed_turn_counts(mutation):
    row = _semantic(_row("alloya", "question", "clean", 0, 100, None, None), (0,))
    match mutation:
        case "absent":
            row["checks"]["details"].pop("useful_answer_ms")
        case "duplicate":
            row["checks"]["details"]["useful_answer_ms"] *= 2
        case "unfinished":
            row["status"] = "running"
        case "missing_call":
            row["cost_details"] = None

    result = report.cell([row])

    assert result.useful_answer_observed_turns == 0
    assert result.useful_answer_missing_turns == 1


def test_mixed_legacy_and_current_rows_do_not_retroactively_credit_semantic_results():
    legacy = _row("alloya", "question", "clean", 0, 100, None, None)
    current = _semantic(_row("alloya", "question", "clean", 1, 100, None, None), (0,))
    no_question = _semantic(_row("alloya", "bystander_only", "cafe_loud", 2, None, 0, None), ())
    legacy["checks"]["details"]["useful_answer_ms"] = current["checks"]["details"]["useful_answer_ms"]

    result = report.cell([legacy, current, no_question])

    assert result.attempts == 3
    assert result.heard_grounded == result.legacy_heard_grounded == report.wilson(1, 1)
    assert result.legacy_question_calls == result.planned_question_turns == result.useful_answer_observed_turns == 1
    assert report.cell([legacy]).heard_grounded is None
    assert report.cell([legacy]).useful_answer_onset_ms_p50 is None


def test_recognition_and_judge_costs_keep_failed_requests_unknown_and_currencies_separate(tmp_path):
    row = _semantic(_row("alloya", "followup", "clean", 0, 100, None, None), (0, 2, 3))
    for evaluation in row["evaluations"]:
        evaluation["usage"] = {"submitted_bytes": 16000, "completed": True}
    row["evaluations"][0].update({"cost_known": True, "provider_amount": 0.1626, "currency": "RUB"})
    row["evaluations"][0]["assessment"].update({"cost_known": True, "estimated_amount": "0.0005", "currency": "USD"})
    row["evaluations"][1]["assessment"].update({"status": "failed", "cost_known": False, "usage": None})
    row["evaluations"][2].update(
        {"status": "failed", "cost_known": False, "usage": {"submitted_bytes": 16000, "completed": False}}
    )
    row["evaluations"][2]["assessment"] = {"status": "unavailable"}
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / f"{row['id']}.json").write_text(json.dumps(row))

    text = report.write_report(tmp_path).read_text()
    result = report.cell([row])

    assert (result.evaluation_requests, result.evaluation_unknown_costs) == (3, 2)
    assert result.evaluation_known_cost == {"RUB": 0.1626}
    assert (result.assessment_requests, result.assessment_unknown_costs) == (2, 1)
    assert result.assessment_known_cost == {"USD": 0.0005}
    assert result.known_cost_minor == {}
    assert "Evaluation recognition requests / unknown costs (separate) | 3 / 2" in text
    assert "Evaluation judge attempts / unknown costs (separate) | 2 / 1" in text
    assert "0.1626 RUB" in text and "0.0005 USD" in text
    row["evaluations"][0]["assessment"]["cost_known"] = False
    assert report.assessment_cost_text(report.cell([row])) == "unknown"
    row["evaluations"][0]["assessment"].update({"cost_known": True, "estimated_amount": "0"})
    assert report.assessment_cost_text(report.cell([row])) == "0.0000 USD"
    row["evaluations"][2]["assessment"]["prompt"] = "Retained judge request which timed out without a response"
    result = report.cell([row])
    assert (result.assessment_requests, result.assessment_unknown_costs) == (3, 2)


def test_cache_preflight_fails_without_creating_or_synthesizing_a_missing_asset(tmp_path):
    with pytest.raises(FileNotFoundError):
        report.preflight_sources(tmp_path, "v1", bank.planned_attempts("v1", 0, 1, ()))

    assert list(tmp_path.iterdir()) == []


def _v2_cache(tmp_path, monkeypatch):
    attempts = bank.planned_attempts("v2", 0, 2, tuple(SELECTED_V2.split(",")))
    pcm = (b"\x00\x10\x00\xf0") * 1200
    clips = tmp_path / report.mixer.CLIP_DIR.relative_to(report.mixer.BACKEND_DIR)
    demand = tmp_path / report.mixer.DEMAND_DIR.relative_to(report.mixer.BACKEND_DIR)
    clips.mkdir(parents=True)
    demand.mkdir(parents=True)
    (clips / f"{hashlib.sha256(report.V1_QUESTION.encode()).hexdigest()}.pcm").write_bytes(pcm)
    for row in attempts:
        for turn in bank.v2_turns(row["case"], row["repeat"]):
            key = f"{row['voice']}\n{row['speed']}\n{turn.text}"
            (clips / f"{hashlib.sha256(key.encode()).hexdigest()}.pcm").write_bytes(pcm)
    audio = io.BytesIO()
    with wave.open(audio, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(report.mixer.RATE)
        output.writeframes(pcm)
    archive = demand / "STRAFFIC_16k.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("STRAFFIC/ch01.wav", audio.getvalue())
    monkeypatch.setitem(report.mixer.DEMAND_ARCHIVES, "STRAFFIC", hashlib.md5(archive.read_bytes()).hexdigest())
    return attempts, clips


def test_selected_v2_plan_retains_eight_calls_fourteen_answers_and_a_missing_shard(tmp_path, monkeypatch):
    attempts, _ = _v2_cache(tmp_path, monkeypatch)
    monkeypatch.setattr(report.mixer, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(report.mixer, "CLIP_DIR", tmp_path / "output/answer-policy-20260921.5TpnV8/caller-clips")
    monkeypatch.setattr(report.mixer, "DEMAND_DIR", tmp_path / "output/noise-soundscapes-20260921.vIAPmp")
    directory = tmp_path / "pilot"
    path = report.write_plan(directory, "v2", "alloya", 2, 2, SELECTED_V2, {})
    manifest = json.loads(path.read_text())
    planned = manifest["planned_attempts"]
    assert len(planned) == len({row["id"] for row in planned}) == 8
    assert sum(row["planned_questions"] for row in planned) == 14
    assert manifest["runner_bounds"]["max_evaluation_recognitions"] == 14
    assert manifest["runner_bounds"]["max_evaluation_judgments"] == 14
    assert manifest["runner_bounds"]["capture_timeout_s"] == 180
    assert {row["voice"] for row in planned} == {"filipp", "jane"}
    assert {row["speed"] for row in planned} == {1.0}
    assert [sum(row["shard"] == shard for row in planned) for shard in (0, 1)] == [4, 4]
    assert (
        bank.planned_attempts("v2", 0, 1, tuple(SELECTED_V2.split(",")))
        + bank.planned_attempts("v2", 1, 1, tuple(SELECTED_V2.split(",")))
        == attempts
    )
    before_start = report.cell(report.load_runs(directory))
    assert before_start.attempts == before_start.unstarted == 8
    assert before_start.planned_question_turns == 14
    assert before_start.heard_grounded == report.wilson(0, 8)
    runs = directory / "alloya/shard-0/runs"
    runs.mkdir(parents=True)
    for declared in planned[:4]:
        row = _semantic(
            _row("alloya", declared["case"], declared["condition"], 0, 800, None, None),
            (0, 1) if declared["case"] == "correction" else (1,),
        )
        row.update({**declared, "status": "completed"})
        (runs / f"{row['id']}.json").write_text(json.dumps(row))
    report.write_report(directory)
    assert "Every call plays the same recorded caller question" not in (directory / "REPORT.md").read_text()
    after = report.cell(report.load_runs(directory))
    assert (after.completed, after.unstarted, after.planned_question_turns) == (4, 4, 14)
    assert after.heard_grounded == report.wilson(4, 8)
    assert json.loads(path.read_text()) == manifest
    observed = runs / f"{planned[0]['id']}.json"
    original = json.loads(observed.read_text())
    for field, value in (
        ("voice", "ermil"),
        ("speed", 1.15),
        ("caller_gain_db", -12.0),
        ("planned_says", 1),
        ("suite", "v1"),
    ):
        observed.write_text(json.dumps({**original, field: value}))
        with pytest.raises(ValueError, match="input identity changed"):
            report.load_runs(directory)


@pytest.mark.parametrize(
    "cases,repeats,shards",
    [
        ("correction/missing", 2, 2),
        ("unknown", 2, 2),
        ("correction/clean,", 2, 2),
        ("correction/clean,correction/clean", 2, 2),
        (SELECTED_V2, 3, 2),
        (SELECTED_V2, 2, 0),
    ],
)
def test_v2_root_plan_rejects_invalid_selection_before_creating_output(tmp_path, cases, repeats, shards):
    directory = tmp_path / "pilot"
    with pytest.raises(ValueError):
        report.write_plan(directory, "v2", "alloya", repeats, shards, cases, {})
    assert not directory.exists()


def test_v2_cache_failure_keeps_the_root_denominator_without_replacements(tmp_path, monkeypatch):
    monkeypatch.setattr(report.mixer, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(report.mixer, "CLIP_DIR", tmp_path / "clips")
    monkeypatch.setattr(report.mixer, "DEMAND_DIR", tmp_path / "demand")
    directory = tmp_path / "pilot"
    with pytest.raises(FileNotFoundError):
        report.write_plan(directory, "v2", "alloya", 2, 2, SELECTED_V2, {})
    result = report.cell(report.load_runs(directory))
    assert result.attempts == result.unstarted == 8
    assert result.planned_question_turns == 14
    assert (directory / "REPORT.md").is_file()
    assert not (tmp_path / "clips").exists()
    assert "cache_preflight" not in json.loads((directory / "manifest.json").read_text())


def test_v2_cached_sources_pin_selected_pcm_noise_and_post_normalization_quiet_gain(tmp_path, monkeypatch):
    attempts, clips = _v2_cache(tmp_path, monkeypatch)
    frozen = report.preflight_sources(tmp_path, "v2", attempts)
    assert len(frozen["sources"]) == 10
    assert len(frozen["prepared"]) == 8
    clean = frozen["prepared"]["0-correction-clean"]
    quiet = frozen["prepared"]["0-correction-quiet_clean"]
    for normal, low in zip(clean, quiet, strict=True):
        assert normal["source_sha256"] == low["source_sha256"]
        assert normal["pcm_sha256"] != low["pcm_sha256"]
        assert low["caller_gain_db"] == -12.0
        regular_clip = bank.voiced_clip(clips, normal["text"], "filipp", 1.0, frozen["caller_reference_rms"], 0.0)
        quiet_clip = bank.voiced_clip(clips, normal["text"], "filipp", 1.0, frozen["caller_reference_rms"], -12.0)
        assert quiet_clip.samples == pytest.approx(regular_clip.samples * 10 ** (-12 / 20))
    subset = report.preflight_sources(tmp_path, "v2", attempts[:1])
    report.verify_preflight(frozen, subset)
    clip = tmp_path / clean[1]["source"]
    original = clip.read_bytes()
    clip.write_bytes((b"\x00\x20\x00\xe0") * (len(original) // 4))
    with pytest.raises(ValueError, match="cached benchmark input changed"):
        report.verify_preflight(frozen, report.preflight_sources(tmp_path, "v2", attempts[:1]))
    for invalid in (b"", b"\x01", b"\x00\x00" * 100):
        clip.write_bytes(invalid)
        with pytest.raises(ValueError, match="invalid cached PCM16"):
            report.preflight_sources(tmp_path, "v2", attempts[:1])


def test_v2_rotation_distinguishes_twenty_pairs_from_the_full_cartesian_cycle():
    short = bank.planned_attempts("v2", 0, 20, ("question/clean",))
    full = bank.planned_attempts("v2", 0, 192, ("question/clean",))
    assert len({(row["question"], row["voice"], row["speed"]) for row in short}) == 20
    assert {(row["question"], row["voice"], row["speed"]) for row in full} == {
        (question.key, voice, speed) for question in bank.QUESTIONS for voice, speed in bank.CALLER_VARIANTS
    }
