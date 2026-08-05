import ast
from pathlib import Path

import pytest
import tests.e2e
import tests.manual

MANUAL_DIR = Path(tests.manual.__file__).parent
E2E_SEED = Path(tests.e2e.__file__).parent / "seed.py"
ASSEMBLER = "assemble_system_prompt"
OPERATOR_PROMPT_NAMES = {"KB_SALON_PROMPT", "SALON_PROMPT", "PROHIBITION_HEAVY_PROMPT", "SHARED_BEHAVIOUR"}

REQUIRED_KWARGS = {
    "TeammateRef": (
        ("specialty",),
        "services/call.py always sets specialty=row.specialty, derived once at save time; a roster without it "
        "is a state the production loader cannot emit, and measuring it produced a false 8%-routing defect",
    ),
}

PRODUCTION_LOADERS = {
    "AssistantConfig": "CallService.load_assistant_config() — hand-built config drifts from what a real call carries",
    "ToolClassification": "classify_tools() — hand-built classification skips the writes/unknown split the ledger relies on",
}


def manual_sources() -> list[Path]:
    return sorted(p for p in MANUAL_DIR.glob("*.py") if not p.name.startswith("test_"))


def called_name(node: ast.Call) -> str:
    return node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")


@pytest.mark.parametrize("path", manual_sources(), ids=lambda p: p.name)
def test_realtime_probes_send_the_assembled_prompt(path):
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=False):
            if not (isinstance(key, ast.Constant) and key.value == "instructions"):
                continue
            if isinstance(value, ast.Name) and value.id in OPERATOR_PROMPT_NAMES:
                assert ASSEMBLER in source, (
                    f"{path.name} sends the raw operator prompt as realtime `instructions`. Production sends "
                    f"{ASSEMBLER}(...), which carries KNOWLEDGE_BASE_HINT — measured 0/3 vs 3/3 on the same KB fact."
                )


@pytest.mark.parametrize("path", manual_sources(), ids=lambda p: p.name)
def test_production_shaped_objects_are_not_hand_built(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = called_name(node)
        if name in PRODUCTION_LOADERS:
            pytest.fail(f"{path.name} hand-builds {name}; production builds it via {PRODUCTION_LOADERS[name]}")
        if name in REQUIRED_KWARGS:
            required, why = REQUIRED_KWARGS[name]
            supplied = {kw.arg for kw in node.keywords}
            missing = set(required) - supplied
            assert not missing, f"{path.name} constructs {name} without {sorted(missing)} — {why}"


def test_e2e_seed_gives_every_assistant_a_specialty():
    tree = ast.parse(E2E_SEED.read_text(encoding="utf-8"))
    factories = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_assistant"]
    assert factories, "the e2e assistant factory was renamed; this guard needs repointing"
    keys = {
        key.value
        for factory in factories
        for node in ast.walk(factory)
        if isinstance(node, ast.Dict)
        for key in node.keys
        if isinstance(key, ast.Constant)
    }
    assert "specialty" in keys
