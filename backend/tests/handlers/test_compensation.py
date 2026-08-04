import ast
from pathlib import Path

import src
from src.handlers.call_helpers.compensation import COMPENSATION_PREFIX, CompensationEnum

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
    assert not missing, (
        f"{sorted(missing)} declared but never recorded — a compensation nobody can count is a compensation "
        "nobody retires. Either wire it up or delete the member."
    )


def test_the_marker_is_greppable():
    assert COMPENSATION_PREFIX == "COMPENSATION", "ops greps this prefix to measure the share of compensated turns"
