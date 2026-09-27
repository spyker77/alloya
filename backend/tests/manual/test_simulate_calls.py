import sys
from concurrent.futures import ThreadPoolExecutor

import orjson
import pytest

from tests.handlers._simulation import OPEN_FINDINGS
from tests.manual import simulate_calls


@pytest.mark.parametrize("kind", [None, next(iter(OPEN_FINDINGS)), "caller_words_lost"])
def test_simulation_exit_status_and_retained_evidence(monkeypatch, tmp_path, kind):
    result = {
        "seed": 42,
        "leg": "web",
        "virtual_seconds": 20.0,
        "reply_gaps": [0.5],
        "compensations": {},
        "violations": [{"kind": kind}] if kind else [],
        "turn_tape": [{"kind": "commit", "at": 1.0}],
    }
    monkeypatch.setattr(sys, "argv", ["simulate_calls", "--seeds", "1", "--legs", "web", "--workers", "1"])
    monkeypatch.setattr(simulate_calls, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(simulate_calls, "run", lambda job: result)
    monkeypatch.setattr(simulate_calls, "OUTPUT", tmp_path)

    status = simulate_calls.main()

    assert status == int(kind is not None and kind not in OPEN_FINDINGS)
    files = list(tmp_path.glob("*.json"))
    assert len(files) == int(kind is not None)
    if files:
        assert orjson.loads(files[0].read_bytes()) == result


@pytest.mark.parametrize("args", [["--seeds", "0"], ["--seeds", "-1"], ["--legs", ""], ["--workers", "0"]])
def test_an_empty_or_invalid_simulation_cannot_report_success(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["simulate_calls", *args])

    with pytest.raises(SystemExit) as stopped:
        simulate_calls.main()

    assert stopped.value.code == 2
