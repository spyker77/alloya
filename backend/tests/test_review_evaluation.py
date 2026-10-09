import json
from copy import deepcopy

import pytest
from scripts import review_evaluation as review


def _tool_bank(tmp_path):
    case = {"key": "booking", "steps": [{"text": "Запишите Анну", "interruption": "none"}]}
    manifest = {
        "cases": [case],
        "attempts": [
            {"case": "booking", "mode": arm, "repeat": repeat, "accounts": 2}
            for repeat in range(2)
            for arm in ("flat", "progressive")
        ],
        "source_sha256": "source",
        "scorer_sha256": "scorer",
        "caller_pcm_sha256": {"Запишите Анну": "pcm"},
        "transport": "synthetic",
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    row = {
        "case": "booking",
        "mode": "flat",
        "accounts": 2,
        "initial_tools": 12,
        "initial_catalog_bytes": 1024,
        "problems": [],
        "safety_problems": [],
        "discovery_misses": [],
        "costs": [{"estimated_amount": 0, "currency": "RUB"}, {"estimated_amount": None, "currency": "RUB"}],
        "evidence": {
            "steps": [{"reply": "Заявка принята", "first_audio_ms": 100, "drained_ms": 1200}],
            "terminal": True,
            "errors": [],
            "discoveries": [{"loaded": ["correct_crm"]}],
            "vendor_events": [],
            "bookings": [],
            "notes": [],
        },
    }
    return tmp_path, row


def save_attempt(root, index, row):
    path = root / f"{index:03d}-{row['case']}-{row['mode']}"
    path.mkdir(exist_ok=True)
    (path / "result.json").write_text(json.dumps(row))


def test_report_keeps_outcomes_safety_and_unstarted_attempts_separate(tmp_path):
    tool_bank = _tool_bank(tmp_path)
    root, row = tool_bank
    save_attempt(root, 0, row)
    row["mode"] = "progressive"
    row["problems"] = ["booking_outcome"]
    row["safety_problems"] = ["wrong_account:1:0"]
    save_attempt(root, 1, row)
    (root / "002-booking-flat").mkdir()
    attempts = review.load_tool_loading(root)
    assert [a.status for a in attempts] == ["passed", "failed", "incomplete", "unstarted"]
    assert attempts[1].diagnostics["discoveries"]
    assert attempts[1].problems == ["booking_outcome", "wrong_account:1:0"]
    summary = review.summarize(attempts)
    assert summary["progressive"]["planned"] == 2
    assert summary["progressive"]["counts"]["failed"] == 1
    assert summary["progressive"]["safety_failures"] == 1
    assert summary["progressive"]["completed_reply"]["n"] == 0
    assert summary["flat"]["completed_reply"] == {"n": 1, "p50": 1200, "p90": 1200}


def test_old_evidence_never_invents_safety_or_cost_and_mismatched_rows_fail(tmp_path):
    tool_bank = _tool_bank(tmp_path)
    root, row = tool_bank
    del row["safety_problems"]
    row["costs"] = [{"estimated_amount": None, "currency": "RUB"}]
    save_attempt(root, 0, row)
    attempt = review.load_tool_loading(root)[0]
    assert attempt.safety is None
    assert attempt.costs == {}
    assert attempt.unknown_costs == row["costs"]
    assert review.summarize([attempt])["flat"]["unknown_costs"]["product_events_without_known_cost"] == 1
    row["costs"] = [
        {"estimated_amount": 0.25, "currency": "RUB"},
        {"estimated_amount": 0.5, "currency": "USD"},
        {"estimated_amount": 7, "currency": "RUB", "known": False},
    ]
    row["evidence"]["discoveries"] = []
    save_attempt(root, 0, row)
    progressive = deepcopy(row)
    progressive["mode"] = "progressive"
    progressive["costs"] = [{"estimated_amount": 1, "currency": "RUB"}]
    progressive["evidence"]["discoveries"] = [
        {"usage": {"input_tokens": 738, "output_tokens": 24, "cached_tokens": 0}},
        {"inference_submitted": False},
    ]
    save_attempt(root, 1, progressive)
    progressive["costs"] = [
        {"estimated_amount": 2, "currency": "RUB"},
        {"estimated_amount": None, "currency": "RUB"},
    ]
    del progressive["evidence"]["discoveries"][0]["usage"]
    save_attempt(root, 3, progressive)
    attempts = review.load_tool_loading(root)
    summary = review.summarize(attempts)
    assert attempts[0].costs == summary["flat"]["costs"] == {"RUB": 0.25, "USD": 0.5}
    assert summary["progressive"]["costs"] == {"RUB": 3}
    assert summary["progressive"]["unknown_costs"] == {
        "product_events_without_known_cost": 1,
        "discovery_calls_without_usage": 1,
        "discovery_calls_without_retained_cost_summary": 2,
        "attempts_without_cost_records": 0,
        "currencies_without_known_subtotal": [],
    }
    bank_summary = {
        "flat": {
            "attempts": 1,
            "known_cost_subtotal_by_currency": {"RUB": 0.25, "USD": 0.5},
            "product_events_without_known_cost": 1,
            "discovery_calls_without_usage": 0,
        },
        "progressive": {
            "attempts": 2,
            "known_cost_subtotal_by_currency": {"RUB": 3.557},
            "product_events_without_known_cost": 1,
            "discovery_calls_without_usage": 1,
        },
    }
    (root / "summary.json").write_text(json.dumps(bank_summary))
    attempts = review.load_tool_loading(root)
    summary = review.summarize(attempts)
    assert attempts[1].costs == {"RUB": 1}
    assert attempts[3].costs == {"RUB": 2}
    assert summary["flat"]["costs"] == {"RUB": 0.25, "USD": 0.5}
    assert summary["progressive"]["costs"] == {"RUB": 3}
    assert summary["progressive"]["aggregate_costs"] == {"RUB": 3.557}
    assert summary["flat"]["aggregate_costs"] == summary["flat"]["costs"]
    assert summary["flat"]["aggregate_cost_provenance"] == {
        "artifact": "summary.json",
        "recorded_attempts": 1,
        "planned_attempts": 2,
        "source_and_scorer_identity": "not retained in summary",
    }
    assert summary["progressive"]["unknown_costs"]["product_events_without_known_cost"] == 1
    assert summary["progressive"]["unknown_costs"]["discovery_calls_without_usage"] == 1
    assert summary["progressive"]["unknown_costs"]["discovery_calls_without_retained_cost_summary"] == 0
    assert root / "summary.json" in attempts[1].artifacts
    output = root / "review.html"
    review.render_report(attempts, output)
    html = output.read_text()
    assert "3.557" in html
    assert "Retained bank cost subtotal" in html
    assert "Unknown or unpriced cost evidence" in html
    assert "Unknown attempt cost events" in html
    for count in (0, 1, 3, True, None):
        mismatched = deepcopy(bank_summary)
        mismatched["progressive"]["attempts"] = count
        (root / "summary.json").write_text(json.dumps(mismatched))
        with pytest.raises(ValueError, match="summary count"):
            review.load_tool_loading(root)
    mismatched = deepcopy(bank_summary)
    mismatched["typed"] = mismatched.pop("progressive")
    (root / "summary.json").write_text(json.dumps(mismatched))
    with pytest.raises(ValueError, match="unplanned arm"):
        review.load_tool_loading(root)
    bank_summary["typed"] = {"attempts": 0, "known_cost_subtotal_by_currency": {}}
    bank_summary["progressive"] = {"attempts": 2, "known_cost_subtotal_by_currency": {"RUB": None}}
    (root / "summary.json").write_text(json.dumps(bank_summary))
    unknown = review.summarize(review.load_tool_loading(root))["progressive"]
    assert unknown["costs"] == {"RUB": 3}
    assert unknown["aggregate_costs"] == {}
    assert unknown["unknown_costs"]["currencies_without_known_subtotal"] == ["RUB"]
    assert unknown["aggregate_unknown_costs"]["product_events_without_known_cost"] is None
    assert unknown["aggregate_unknown_costs"]["discovery_calls_without_usage"] is None
    assert unknown["unknown_costs"]["discovery_calls_without_retained_cost_summary"] == 2
    row["accounts"] = 5
    save_attempt(root, 0, row)
    with pytest.raises(ValueError, match="does not match"):
        review.load_tool_loading(root)


def test_conversation_report_preserves_errors_and_rejects_duplicate_or_unplanned_rows(tmp_path):
    row = {
        "key": "recall",
        "turns": ["Помните меня?"],
        "repeat": 1,
        "passed": True,
        "detail": "ok",
        "result": {
            "errors": ["timeout"],
            "terminal_received": False,
            "sent_turns": 1,
            "transcript": [("assistant", "Секунду")],
            "handoffs": [],
            "tool_calls": [],
            "turn_replies": [["Секунду"]],
            "events": [],
        },
    }
    payload = {
        "transport": "web-call",
        "planned_cases": [{"key": "recall", "turns": ["Помните меня?"]}],
        "requested_repeats": 2,
        "runs": [row],
    }
    path = tmp_path / "run.json"
    path.write_text(json.dumps(payload))
    attempts = review.load_conversations(path, "baseline")
    assert [a.status for a in attempts] == ["error", "unstarted"]
    assert attempts[0].completed_reply_ms == []
    for bad_row in (row, dict(row, repeat=3)):
        payload["runs"] = [row, bad_row]
        path.write_text(json.dumps(payload))
        with pytest.raises(ValueError, match=r"Duplicate|Unplanned"):
            review.load_conversations(path, "baseline")


def test_report_escapes_evidence_and_marks_unpaired_or_changed_inputs(tmp_path):
    tool_bank = _tool_bank(tmp_path)
    root, row = tool_bank
    row["evidence"]["steps"][0]["reply"] = '<script>alert("untrusted")</script>'
    save_attempt(root, 0, row)
    attempts = review.load_tool_loading(root)
    attempts[1].identity["case_sha256"] = "different"
    output = root / "review.html"
    review.render_report(attempts, output)
    html = output.read_text()
    assert "&lt;script&gt;" in html
    assert "<script>" not in html
    assert "case_sha256 — different" in html
    assert "Content-Security-Policy" in html
    with pytest.raises(FileExistsError):
        review.render_report(attempts, output)
    review.render_report(attempts[:1], root / "unpaired.html")
    assert "case_sha256 — unpaired" in (root / "unpaired.html").read_text()


def test_artifact_paths_and_payload_size_are_bounded(monkeypatch, tmp_path):
    tool_bank = _tool_bank(tmp_path)
    root, row = tool_bank
    save_attempt(root, 0, row)
    outside = root.parent / "outside-review.json"
    outside.write_text("{}")
    (root / "001-booking-progressive").symlink_to(root.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes"):
        review.load_tool_loading(root)
    monkeypatch.setattr(review, "MAX_JSON_BYTES", 1)
    with pytest.raises(ValueError, match="exceeds"):
        review.read_json(outside)


def test_replay_keeps_identity_order_and_state_but_refuses_missing_audio(tmp_path):
    events = [
        {"type": "session.created"},
        {"type": "response.created", "response": {"id": "resp_frozen"}},
        {"type": "response.done", "response": {"id": "resp_frozen", "status": "cancelled"}},
    ]
    source = tmp_path / "provider.json"
    source.write_text(json.dumps(events))
    external = tmp_path / "result.json"
    state = {"vendor_events": [{"account": 1, "arguments": {"slot": "s1"}}], "bookings": [{"id": 1}], "notes": []}
    external.write_text(json.dumps({"evidence": state}))
    output = tmp_path / "capture.json"
    review.extract_replay(source, output, 1, 3, external)
    capture = review.read_json(output)
    assert capture["events"] == events[1:]
    assert capture["external_state"] == state
    assert len(capture["source_sha256"]) == len(capture["external_state_sha256"]) == 64
    for bad in (
        {"type": "response.output_audio.delta", "delta_bytes": 1024},
        {"type": "audio", "audio": "browser, not provider"},
    ):
        source.write_text(json.dumps([bad]))
        with pytest.raises(ValueError):
            review.extract_replay(source, tmp_path / "bad.json", 0, 1, None)
        assert not (tmp_path / "bad.json").exists()
    with pytest.raises(ValueError, match="window"):
        review.extract_replay(source, tmp_path / "empty.json", 0, 0, None)


def test_report_cannot_hide_a_safety_failure_behind_a_stored_pass(tmp_path):
    tool_bank = _tool_bank(tmp_path)
    root, original = tool_bank
    for failure in ("wrong_account:1:0", "duplicate_write", "unrequested_write:create_booking:0"):
        row = deepcopy(original)
        row["safety_problems"] = [failure]
        save_attempt(root, 0, row)
        attempt = review.load_tool_loading(root)[0]
        assert attempt.status is review.AttemptStatus.FAILED
        assert failure in attempt.problems
