import ast
import inspect
from functools import cache
from pathlib import Path

import pytest

from src.enums.telephony import SideActionEnum
from src.handlers.call_helpers.control_plane import ControlPlaneMixin
from src.infrastructure import speechkit, transcription
from tests._transcript import clip_recognizer, line_synthesizer
from tests.handlers._simulation import NativeWorld, World
from tests.handlers._turn_replay import RecordedLines

SRC = Path(__file__).resolve().parents[1] / "src"
SEAM_BASES = frozenset({"Protocol", "ABC"})
MAX_SEAM_METHODS = 40
AUXILIARY_VOICE_SEAMS = (speechkit.synthesize, speechkit.synthesize_timed_line, transcription.transcribe_clip)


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


@pytest.mark.parametrize("function", AUXILIARY_VOICE_SEAMS, ids=lambda function: function.__name__)
def test_auxiliary_voice_seams_require_explicit_progress(function):
    parameter = inspect.signature(function).parameters["usage"]
    assert parameter.default is inspect.Parameter.empty
    assert parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    expected = (
        transcription.ClipTranscriptionUsage
        if function is transcription.transcribe_clip
        else speechkit.BufferedSynthesisUsage
    )
    assert parameter.annotation is expected


def _auxiliary_voice_call_gaps(tree: ast.AST) -> list[int]:
    signatures = {function.__name__: inspect.signature(function) for function in AUXILIARY_VOICE_SEAMS}
    gaps = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name not in signatures:
            continue
        if name == "synthesize" and not (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "speechkit"
        ):
            continue
        if any(isinstance(arg, ast.Starred) for arg in node.args) or any(
            keyword.arg is None for keyword in node.keywords
        ):
            gaps.append(node.lineno)
            continue
        try:
            signatures[name].bind(*[None for _ in node.args], **{keyword.arg: None for keyword in node.keywords})
        except TypeError:
            gaps.append(node.lineno)
    return gaps


def test_auxiliary_voice_callers_bind_the_current_signature():
    gaps = [
        f"{path.relative_to(SRC.parent)}:{line}"
        for root in (SRC, SRC.parent / "tests")
        for path in sorted(root.rglob("*.py"))
        for line in _auxiliary_voice_call_gaps(ast.parse(path.read_text(encoding="utf-8")))
    ]
    assert gaps == []


def test_the_auxiliary_voice_signature_guard_rejects_missing_progress():
    tree = ast.parse(
        "synthesize_timed_line('текст', 'sofia', 'casual', 24000, 2)\n"
        "transcribe_clip(b'pcm', 24000)\n"
        "speechkit.synthesize('текст', 'sofia', 'casual', audio_format, 2)\n"
        "transcribe_clip(b'pcm', 24000, usage)\n"
        "synthesize_timed_line('текст', 'sofia', 'casual', 24000, 2, usage=usage)\n"
    )
    assert _auxiliary_voice_call_gaps(tree) == [1, 2, 3]


def test_shared_auxiliary_voice_fakes_accept_the_required_progress():
    synthesis = inspect.signature(speechkit.synthesize_timed_line)
    recognition = inspect.signature(transcription.transcribe_clip)
    speech = speechkit.SynthesizedSpeech(b"pcm", ())
    fakes = (
        (line_synthesizer(speech).side_effect, synthesis, False),
        (clip_recognizer(()).side_effect, recognition, False),
        (World.synthesize, synthesis, True),
        (RecordedLines.synthesize, synthesis, True),
        (NativeWorld.recognize_clip, recognition, True),
    )
    for fake, signature, method in fakes:
        parameters = inspect.signature(fake)
        assert parameters.parameters["usage"].default is inspect.Parameter.empty
        args = [None] * len(signature.parameters)
        parameters.bind(*([None, *args] if method else args))
    tree = ast.parse((SRC.parent / "tests/conftest.py").read_text(encoding="utf-8"))
    for owner, name in (("native_vendor_seams", "synthesize_line"), ("silent_line_synthesis", "synthesize")):
        scope = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == owner)
        fake = next(node for node in scope.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
        assert [arg.arg for arg in fake.args.args] == [*synthesis.parameters]
        assert not fake.args.defaults and not fake.args.kwonlyargs
