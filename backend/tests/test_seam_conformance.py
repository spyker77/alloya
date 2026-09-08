import ast
import inspect
from functools import cache
from pathlib import Path

from src.ai.agents.control_agent import SideActionEnum
from src.handlers.call_helpers.control_plane import ControlPlaneMixin

SRC = Path(__file__).resolve().parents[1] / "src"
SEAM_BASES = frozenset({"Protocol", "ABC"})
MAX_SEAM_METHODS = 40


def _methods(node: ast.ClassDef) -> set[str]:
    return {m.name for m in node.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}


@cache
def _classes() -> tuple[tuple[str, ast.ClassDef], ...]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        module = str(path.relative_to(SRC.parent))
        found.extend(
            (module, node)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.ClassDef)
        )
    return tuple(found)


def seams() -> dict[str, set[str]]:
    found = {}
    for _, node in _classes():
        bases = {getattr(b, "id", getattr(b, "attr", "")) for b in node.bases}
        methods = _methods(node)
        if bases & SEAM_BASES and methods and len(methods) <= MAX_SEAM_METHODS:
            found[node.name] = methods
    return found


def incomplete_implementations() -> list[str]:
    declared = seams()
    gaps: list[str] = []
    for module, node in _classes():
        defined = _methods(node)
        if not defined:
            continue
        for name, required in declared.items():
            if node.name == name:
                continue
            if len(defined & required) < max(2, len(required) // 2):
                continue
            missing = sorted(required - defined)
            if missing:
                gaps.append(f"{module}:{node.lineno} {node.name} implements {name} but is missing {missing}")
    return sorted(gaps)


def test_every_seam_implementation_answers_the_whole_protocol():
    assert incomplete_implementations() == []


def test_the_guard_can_see_the_seams_it_claims_to_check():
    assert len(seams()) >= 10


def undispatched_side_actions() -> list[str]:
    dispatch = inspect.getsource(ControlPlaneMixin._cp_dispatch_side_action)
    return [action.name for action in SideActionEnum if f"SideActionEnum.{action.name}" not in dispatch]


def test_every_side_action_the_classifier_can_emit_has_a_branch_that_performs_it():
    assert undispatched_side_actions() == []
