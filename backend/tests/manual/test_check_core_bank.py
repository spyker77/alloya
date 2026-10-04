import json
import sys
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.manual import _dev_backend as backend
from tests.manual import check_core_bank as bank


def test_core_bank_uses_the_shared_command_and_preserves_failed_attempts(monkeypatch, tmp_path):
    execute = Mock(return_value=SimpleNamespace(returncode=1))
    monkeypatch.setattr(bank.subprocess, "run", execute)
    evidence, status = bank.run_block(
        backend.Arm("candidate", {}, None),
        2,
        "robustness",
        "deep_multi_shift",
        3,
        tmp_path,
    )
    assert status == 1
    assert evidence == tmp_path / "candidate-2.json"
    assert execute.call_args.args[0] == [
        sys.executable,
        "-m",
        "tests.manual.check_conversations",
        "--set",
        "robustness",
        "--only",
        "deep_multi_shift",
        "--runs",
        "3",
        "--output",
        str(evidence),
    ]
    assert execute.call_args.kwargs["check"] is False
    assert execute.call_args.kwargs["cwd"] == bank.BACKEND_DIR


def test_arms_parse_names_and_overrides():
    assert backend.parse_arm("baseline") == backend.Arm("baseline", {}, None)
    assert backend.parse_arm("spaced:SILENCE_TIMEOUT_SECONDS=400,X=y") == backend.Arm(
        "spaced",
        {"SILENCE_TIMEOUT_SECONDS": "400", "X": "y"},
        None,
    )
    assert backend.parse_arm("rung3:EOU_RUNG_THRESHOLDS=[0.99,0.96,0.90],SILENCE_TIMEOUT_SECONDS=250") == backend.Arm(
        "rung3",
        {"EOU_RUNG_THRESHOLDS": "[0.99,0.96,0.90]", "SILENCE_TIMEOUT_SECONDS": "250"},
        None,
    )
    with pytest.raises(ValueError):
        backend.parse_arm(":A=1")
    with pytest.raises(ValueError):
        backend.parse_arm("arm:novalue")


def test_sources_name_an_arm_and_a_backend_tree(tmp_path):
    (tmp_path / "src").mkdir()

    assert backend.parse_source(f"baseline={tmp_path}") == ("baseline", tmp_path.resolve())
    for spec in ("baseline", f"={tmp_path}", "baseline=", f"baseline={tmp_path / 'missing'}"):
        with pytest.raises(ValueError):
            backend.parse_source(spec)


def test_blocks_alternate_the_arm_order():
    arms = [backend.Arm("a", {}, None), backend.Arm("b", {}, None)]

    order = [(block, arm.name) for block, arm in backend.interleave(arms, 3)]

    assert order == [(1, "a"), (1, "b"), (2, "b"), (2, "a"), (3, "a"), (3, "b")]


def test_the_override_compose_passes_the_arm_environment_and_source(tmp_path):
    assert backend.override_compose(backend.Arm("spaced", {"SILENCE_TIMEOUT_SECONDS": "400"}, None)) == (
        'services:\n  backend:\n    environment:\n      SILENCE_TIMEOUT_SECONDS: "400"\n'
    )
    assert backend.override_compose(backend.Arm("committed", {}, tmp_path)) == (
        f'services:\n  backend:\n    volumes:\n      - "{tmp_path}:/app"\n'
    )


LOG = """
backend-1  | 2026-09-16T10:00:01+0000 INFO Web call 11111111-1111-1111-1111-111111111111 - caller turn 1 committed: reason=model rescores=0
backend-1  | 2026-09-16T10:00:02+0000 INFO Web call 11111111-1111-1111-1111-111111111111 - provider cancelled the response: reason=turn_detected
backend-1  | 2026-09-16T10:00:03+0000 INFO Web call 11111111-1111-1111-1111-111111111111 - caller turn 2 provisionally committed: reason=cap rescores=0
backend-1  | 2026-09-16T10:00:04+0000 WARNING Web call 11111111-1111-1111-1111-111111111111 - reconnecting realtime session (1/1)
backend-1  | 2026-09-16T10:00:05+0000 INFO Web call 22222222-2222-2222-2222-222222222222 - caller turn 1 committed: reason=model rescores=1
backend-1  | 2026-09-16T10:09:00+0000 INFO Web call 33333333-3333-3333-3333-333333333333 - caller turn 1 committed: reason=model rescores=0
"""


def test_log_counts_are_per_call_and_ignore_provisional_commits():
    counts = bank.log_counts(LOG)

    assert counts["11111111-1111-1111-1111-111111111111"] == Counter(committed=1, cancelled=1, reconnects=1)
    assert counts["22222222-2222-2222-2222-222222222222"] == Counter(committed=1)


def test_the_log_window_keeps_only_the_blocks_lines():
    window = bank.log_window(
        LOG,
        datetime(2026, 9, 16, 10, 0, 0, tzinfo=UTC),
        datetime(2026, 9, 16, 10, 0, 10, tzinfo=UTC),
    )

    assert "33333333" not in window
    assert "22222222" in window


def test_the_arm_report_joins_harness_scores_with_log_counts(tmp_path):
    evidence = tmp_path / "baseline-1.json"
    evidence.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "key": "context_pickup",
                        "passed": True,
                        "result": {
                            "events": [
                                {
                                    "type": "call_ended",
                                    "compensations": {"provider_cancelled_response": 1},
                                    "turn_latency": {
                                        "turn_count": 2,
                                        "unanswered": 0,
                                        "inference": {"values_ms": [600.0, 900.0]},
                                        "felt": {"values_ms": [700.0, 1000.0]},
                                        "first_audio": {"values_ms": [700.0, 1000.0]},
                                        "sources": {"first_audio": {"provider": 2}, "answer": {"provider": 2}},
                                    },
                                    "turn_tape": [],
                                }
                            ]
                        },
                    }
                ]
            }
        )
    )
    calls = bank.kpis.load_harness_calls([evidence])

    report = bank.arm_report(calls, bank.log_counts(LOG))

    assert report["calls"] == 1
    assert report["felt_ms"] == {"p50": 1000.0, "p90": 1000.0, "max": 1000.0}
    assert report["log"]["calls"] == 3
    assert report["log"]["committed_turns"] == 3
    assert report["log"]["cancellations_per_committed_turn"] == pytest.approx(0.333, abs=0.001)
    assert report["log"]["reconnects"] == 1
    assert report["ambiguous_transcripts"] == 0


def test_the_compose_command_uses_absolute_override_paths(tmp_path):
    arm = backend.Arm("spaced", {"SILENCE_TIMEOUT_SECONDS": "150"}, None)
    command = backend.compose_command(arm, tmp_path)

    override = tmp_path / "compose.spaced.yml"
    assert override.read_text() == backend.override_compose(arm)
    assert command == [
        "docker",
        "compose",
        "-f",
        str(bank.COMPOSE_FILE),
        "-f",
        str(override.resolve()),
        "up",
        "-d",
        "--force-recreate",
        "--no-deps",
        "backend",
    ]
    assert backend.compose_command(backend.Arm("committed", {}, tmp_path), tmp_path)[4:6] == [
        "-f",
        str((tmp_path / "compose.committed.yml").resolve()),
    ]
    assert backend.compose_command(backend.Arm("baseline", {}, None), tmp_path)[4:] == [
        "up",
        "-d",
        "--force-recreate",
        "--no-deps",
        "backend",
    ]


def test_a_block_is_skipped_when_the_arm_did_not_reach_the_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(
        bank.subprocess,
        "run",
        lambda *args, **kwargs: type("Done", (), {"returncode": 0, "stdout": "", "stderr": ""})(),
    )
    monkeypatch.setattr(backend, "wait_for_backend", lambda: True)
    monkeypatch.setattr(backend, "backend_environment", lambda: {"SILENCE_TIMEOUT_SECONDS": "250"})
    monkeypatch.setattr(backend, "backend_app_mount", lambda: str(backend.BACKEND_DIR))

    assert backend.restart_backend(backend.Arm("spaced", {"SILENCE_TIMEOUT_SECONDS": "150"}, None), tmp_path) is False
    assert backend.restart_backend(backend.Arm("baseline", {}, None), tmp_path) is True
    assert backend.restart_backend(backend.Arm("committed", {}, tmp_path), tmp_path) is False
    monkeypatch.setattr(backend, "backend_app_mount", lambda: str(tmp_path))
    assert backend.restart_backend(backend.Arm("committed", {}, tmp_path), tmp_path) is True
