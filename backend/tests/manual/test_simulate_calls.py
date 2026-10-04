import sys
from concurrent.futures import ThreadPoolExecutor

import orjson
import pytest

from tests.manual import simulate_calls


@pytest.mark.parametrize(
    "kind",
    [
        None,
        "double_answer",
        "narration_unanswered_after_reconnect",
        "caller_words_lost",
        "pre_admission_speech_loss",
        "native_history_lost",
    ],
)
def test_simulation_exit_status_and_retained_evidence(monkeypatch, tmp_path, capsys, kind):
    result = {
        "seed": 42,
        "leg": "web",
        "virtual_seconds": 20.0,
        "reply_gaps": [0.5],
        "compensations": {},
        "knowledge": {},
        "violations": [{"kind": kind}] if kind else [],
        "turn_tape": [{"kind": "commit", "at": 1.0}],
        "native": [{"kind": "intake", "admitted_frames": [1], "recognized_words": {"вопрос": 1}}],
    }
    jobs = []

    def run(job):
        jobs.append(job)
        return result

    args = ["simulate_calls", "--seeds", "1", "--legs", "web", "--workers", "1"]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(simulate_calls, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(simulate_calls, "run", run)
    monkeypatch.setattr(simulate_calls, "OUTPUT", tmp_path)

    status = simulate_calls.main()

    assert status == int(kind is not None)
    assert jobs == [(0, "web")]
    runs = list(tmp_path.iterdir())
    assert len(runs) == 1
    summary = capsys.readouterr().out
    assert f"engine: cascade; run output: {runs[0]}" in summary
    assert "OPEN FINDING" not in summary
    if kind:
        assert f"VIOLATION {kind}: 1 calls" in summary
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == int(kind is not None)
    if files:
        assert orjson.loads(files[0].read_bytes()) == result


@pytest.mark.parametrize("args", [["--seeds", "0"], ["--seeds", "-1"], ["--legs", ""], ["--workers", "0"]])
def test_an_empty_or_invalid_simulation_cannot_report_success(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["simulate_calls", *args])

    with pytest.raises(SystemExit) as stopped:
        simulate_calls.main()

    assert stopped.value.code == 2


def test_the_report_counts_what_the_knowledge_path_did(monkeypatch, tmp_path, capsys):
    result = {
        "seed": 7,
        "leg": "telephony",
        "virtual_seconds": 20.0,
        "reply_gaps": [0.5],
        "compensations": {},
        "knowledge": {"search": 2},
        "violations": [],
        "turn_tape": [],
    }
    monkeypatch.setattr(sys, "argv", ["simulate_calls", "--seeds", "2", "--legs", "telephony", "--workers", "1"])
    monkeypatch.setattr(simulate_calls, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(simulate_calls, "run", lambda job: result)
    monkeypatch.setattr(simulate_calls, "OUTPUT", tmp_path)

    simulate_calls.main()

    assert "knowledge: search=4" in capsys.readouterr().out


def test_retained_simulation_tapes_are_never_overwritten(tmp_path):
    result = {
        "seed": 42,
        "leg": "web",
        "virtual_seconds": 20.0,
        "reply_gaps": [],
        "compensations": {},
        "knowledge": {},
        "violations": [{"kind": "double_answer"}],
        "turn_tape": [],
    }
    path = tmp_path / "web-42.json"
    path.write_bytes(b"original tape")

    with pytest.raises(FileExistsError):
        simulate_calls.report([result], 1.0, tmp_path)

    assert path.read_bytes() == b"original tape"
