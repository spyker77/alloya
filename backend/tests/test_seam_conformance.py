import ast
import inspect
from functools import cache
from pathlib import Path

import pytest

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
        methods = _methods(node)
        if _base_names(node) & SEAM_BASES and methods and len(methods) <= MAX_SEAM_METHODS:
            found[node.name] = methods
    return found


def _base_names(node: ast.ClassDef) -> set[str]:
    return {getattr(base, "id", getattr(base, "attr", "")) for base in node.bases}


def _implemented(node: ast.ClassDef, concrete: dict[str, ast.ClassDef]) -> set[str]:
    methods = _methods(node)
    for name in _base_names(node):
        parent = concrete.get(name)
        if parent is not None and parent is not node:
            methods |= _implemented(parent, concrete)
    return methods


def incomplete_implementations() -> list[str]:
    declared = seams()
    concrete = {node.name: node for _, node in _classes() if node.name not in declared}
    gaps: list[str] = []
    for module, node in _classes():
        defined = _implemented(node, concrete)
        if not defined:
            continue
        for name, required in declared.items():
            if node.name == name:
                continue
            recognizable = {method for method in defined & required if not method.startswith("__")}
            if name not in _base_names(node) and len(recognizable) < max(2, len(required) // 2):
                continue
            missing = sorted(required - defined)
            if missing:
                gaps.append(f"{module}:{node.lineno} {node.name} implements {name} but is missing {missing}")
    return sorted(gaps)


def test_every_seam_implementation_answers_the_whole_protocol():
    assert incomplete_implementations() == []


def test_the_guard_can_see_the_seams_it_claims_to_check():
    assert len(seams()) >= 10


@pytest.mark.parametrize("explicit", [False, True])
def test_shared_iterator_and_send_names_do_not_establish_a_transcription_implementation(monkeypatch, explicit):
    base = "(TranscriptionStream)" if explicit else ""
    source = f"""
class TranscriptionStream(Protocol):
    def send(self, pcm): ...
    def finish(self): ...
    def __aiter__(self): ...
class Socket{base}:
    def send(self, message): ...
    def __aiter__(self): ...
"""
    nodes = tuple(("test", node) for node in ast.parse(source).body)
    monkeypatch.setitem(globals(), "_classes", lambda: nodes)
    gaps = incomplete_implementations()
    assert bool(gaps) is explicit
    if explicit:
        assert "missing ['finish']" in gaps[0]


@pytest.mark.parametrize("parent", ["Socket", "TranscriptionStream"])
def test_a_subclass_inherits_what_a_concrete_parent_implements_but_not_a_seams_stubs(monkeypatch, parent):
    source = f"""
class TranscriptionStream(Protocol):
    def send(self, pcm): ...
    def finish(self): ...
    def __aiter__(self): ...
class Socket(TranscriptionStream):
    def send(self, pcm): ...
    def finish(self): ...
    def __aiter__(self): ...
class Replay({parent}):
    def send(self, pcm): ...
    def __aiter__(self): ...
"""
    nodes = tuple(("test", node) for node in ast.parse(source).body)
    monkeypatch.setitem(globals(), "_classes", lambda: nodes)
    gaps = incomplete_implementations()
    assert [gap.split()[1] for gap in gaps] == ([] if parent == "Socket" else ["Replay"])


def undispatched_side_actions() -> list[str]:
    dispatch = inspect.getsource(ControlPlaneMixin._cp_dispatch_side_action)
    return [action.name for action in SideActionEnum if f"SideActionEnum.{action.name}" not in dispatch]


def test_every_side_action_the_classifier_can_emit_has_a_branch_that_performs_it():
    assert undispatched_side_actions() == []
