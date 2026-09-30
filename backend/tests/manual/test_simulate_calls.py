import sys
from concurrent.futures import ThreadPoolExecutor

import orjson
import pytest

from src.enums.assistant import VoiceEngineEnum
from tests.handlers._simulation import OPEN_FINDINGS
from tests.manual import simulate_calls


@pytest.mark.parametrize("kind", [None, next(iter(OPEN_FINDINGS)), "caller_words_lost"])
@pytest.mark.parametrize("cancel_on_audio", [False, True])
@pytest.mark.parametrize("engine", list(VoiceEngineEnum))
def test_simulation_exit_status_and_retained_evidence(monkeypatch, tmp_path, capsys, kind, cancel_on_audio, engine):
    result = {
        "seed": 42,
        "leg": "web",
        "virtual_seconds": 20.0,
        "reply_gaps": [0.5],
        "compensations": {},
        "knowledge": {},
        "violations": [{"kind": kind}] if kind else [],
        "turn_tape": [{"kind": "commit", "at": 1.0}],
    }
    jobs = []

    def run(job):
        jobs.append(job)
        return result

    args = ["simulate_calls", "--seeds", "1", "--legs", "web", "--workers", "1", "--engine", engine.value]
    if cancel_on_audio:
        args.append("--cancel-on-uncommitted-audio")
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(simulate_calls, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(simulate_calls, "run", run)
    monkeypatch.setattr(simulate_calls, "OUTPUT", tmp_path)

    status = simulate_calls.main()

    assert status == int(kind is not None and (engine is VoiceEngineEnum.CASCADE or kind not in OPEN_FINDINGS))
    assert jobs == [(0, "web", engine, cancel_on_audio)]
    runs = list(tmp_path.iterdir())
    assert len(runs) == 1
    assert f"engine: {engine.value}; run output: {runs[0]}" in capsys.readouterr().out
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
        "knowledge": {"narration_heard": 1, "first_pass_narrated": 2},
        "violations": [],
        "turn_tape": [],
    }
    monkeypatch.setattr(sys, "argv", ["simulate_calls", "--seeds", "2", "--legs", "telephony", "--workers", "1"])
    monkeypatch.setattr(simulate_calls, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(simulate_calls, "run", lambda job: result)
    monkeypatch.setattr(simulate_calls, "OUTPUT", tmp_path)

    simulate_calls.main()

    assert "knowledge: first_pass_narrated=4, narration_heard=2" in capsys.readouterr().out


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
        simulate_calls.report([result], 1.0, tmp_path, VoiceEngineEnum.CASCADE)

    assert path.read_bytes() == b"original tape"
