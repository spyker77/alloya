import json

import pytest

from tests.manual.noise_bank import benchmark_report as report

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
    assert "| Conservative persisted-text fact probe (not heard grounding) | 2/2 (34%–100%) | 0/1 (0%–79%) |" in text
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
    assert report.cell(runs).heard_grounded == report.wilson(1, 3)


def test_failed_unstarted_and_unfinished_attempts_never_become_success_or_zero_cost(tmp_path):
    runs = tmp_path / "alloya" / "shard-0" / "runs"
    runs.mkdir(parents=True)
    for repeat in range(42):
        row = _row("alloya", "question", "clean", repeat, 800, None, None)
        if repeat:
            row.update(
                {
                    "status": {1: "failed", 2: "running"}.get(repeat, "unstarted"),
                    "planned_says": 1,
                    "checks": None,
                    "run": None,
                    "cost_details": None,
                    "evaluation": None,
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
    assert result["answered"]["hits"] == 1 and result["answered"]["total"] == 42
    assert result["heard_grounded"]["hits"] == 1 and result["heard_grounded"]["total"] == 42
    assert result["heard_grounding_unknown"] == 41
    assert result["cost_unavailable_calls"] == 42
    assert result["known_cost_minor"] == {}
    assert "Grounded useful-answer onset / completion | unavailable" in text
    assert "not a complete call price or invoice" in text
    assert [json.loads((runs / f"{repeat}-question-clean.json").read_text())["status"] for repeat in range(3)] == [
        "completed",
        "failed",
        "running",
    ]


def test_root_plan_retains_a_missing_shard_and_all_42_identities(tmp_path):
    directory = tmp_path / "pilot"
    manifest_path = report.write_v1_plan(
        directory,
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
    assert all(row["status"] == "unstarted" for row in planned)
    assert manifest["runner_bounds"]["max_dial_attempts"] == 42
    assert manifest["runner_bounds"]["max_evaluation_recognitions"] == 36
    assert manifest["runner_bounds"]["runner_retries"] == manifest["runner_bounds"]["evaluation_retries"] == 0
    identity = manifest["identities"]["alloya"]
    assert identity["generation_model"] == "deepseek-v4.1-flash"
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

    with pytest.raises(ValueError, match="invalid v1 benchmark plan"):
        report.write_v1_plan(
            directory,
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


def test_v1_root_plan_accepts_other_positive_divisible_native_benchmarks(tmp_path):
    directory = tmp_path / "comparison"
    path = report.write_v1_plan(
        directory,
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
    assert report.cell([unavailable]).heard_grounded == report.wilson(0, 1)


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

    assert unknown.heard_grounded == report.wilson(0, 1)
    assert (unknown.heard_grounding_unknown, unknown.evaluation_requests, unknown.evaluation_unknown_costs) == (1, 1, 1)
    assert recognized.heard_grounded == report.wilson(1, 1)
    assert recognized.evaluation_known_cost == {"RUB": 0.1626}
    assert recognized.known_cost_minor == {} and recognized.cost_unavailable_calls == 1


def test_cache_preflight_fails_without_creating_or_synthesizing_a_missing_asset(tmp_path):
    with pytest.raises(FileNotFoundError):
        report.preflight_v1(tmp_path)

    assert list(tmp_path.iterdir()) == []
