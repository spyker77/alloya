import ast
from pathlib import Path

import src
from src.handlers.call_helpers import compensation
from src.handlers.call_helpers.compensation import (
    COMPENSATION_PREFIX,
    CompensationEnum,
    drain_compensations,
    record_compensation,
)

SRC = Path(src.__file__).parent


def emitted_kinds() -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "record_compensation"):
                continue
            for arg in node.args:
                if isinstance(arg, ast.Attribute) and getattr(arg.value, "id", "") == "CompensationEnum":
                    found.add(CompensationEnum[arg.attr].value)
    return found


def test_every_declared_compensation_is_actually_emitted():
    declared = {kind.value for kind in CompensationEnum}
    missing = declared - emitted_kinds()
    assert not missing


def test_the_marker_is_greppable():
    assert COMPENSATION_PREFIX == "COMPENSATION"


def test_the_odometer_counts_per_label_and_drains_exactly_once():
    label = "Call odometer-test"
    record_compensation(label, CompensationEnum.KB_DEAD_TURN, "q='цена'")
    record_compensation(label, CompensationEnum.KB_DEAD_TURN, "q='тариф'")
    record_compensation(label, CompensationEnum.IDLE_REENGAGE, "quiet")
    record_compensation("Call other-session", CompensationEnum.KB_DEAD_TURN, "isolation")

    drained = drain_compensations(label)

    assert drained == {"kb_dead_turn": 2, "idle_reengage": 1}
    assert drain_compensations(label) == {}  # a second drain finds nothing — the counter moved, not copied
    assert drain_compensations("Call other-session") == {"kb_dead_turn": 1}


def test_a_session_nobody_drains_leaves_no_counter_behind_once_drained():
    label = "Call leak-test"
    record_compensation(label, CompensationEnum.RESPONSE_OWED, "tick")
    drain_compensations(label)

    assert label not in compensation._counts
