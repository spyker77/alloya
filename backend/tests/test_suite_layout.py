import ast
from pathlib import Path

from scripts.mirror_tests import owner

TESTS = Path(__file__).resolve().parent
CONCERN_SUITES = frozenset({"billing", "e2e", "manual"})
FREE_NAMED_HELPER_SUITES = frozenset({"e2e", "manual"})
SCENARIO_CONTROL_IMPORTS = frozenset({("e2e/test_turn_tape.py", "tests.e2e.test_carrier_leg")})


def _relative(path: Path) -> str:
    return path.relative_to(TESTS).as_posix()


def _is_fixture(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return ast.unparse(target) in ("pytest.fixture", "fixture")


def _fixtures(path: Path) -> list[str]:
    return [
        node.name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any(map(_is_fixture, node.decorator_list))
    ]


def test_every_mirrored_test_module_is_named_after_the_source_module_it_tests():
    strays = [
        _relative(path)
        for path in sorted(TESTS.rglob("test_*.py"))
        if len(path.relative_to(TESTS).parts) > 1
        and path.relative_to(TESTS).parts[0] not in CONCERN_SUITES
        and owner(path) is None
    ]

    assert strays == []


def test_fixtures_are_defined_only_in_a_conftest():
    defined = [
        f"{_relative(path)}::{name}"
        for path in sorted(TESTS.rglob("*.py"))
        if path.name != "conftest.py"
        for name in _fixtures(path)
    ]

    assert defined == []


def test_every_fixture_name_is_defined_once():
    names = [name for conftest in sorted(TESTS.rglob("conftest.py")) for name in _fixtures(conftest)]

    assert sorted({name for name in names if names.count(name) > 1}) == []


def test_a_test_module_never_imports_another_test_module():
    imported = set()
    for path in sorted(TESTS.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            imported.update(
                (_relative(path), module)
                for module in modules
                if module.startswith("tests.") and module.rsplit(".", 1)[-1].startswith("test_")
            )

    assert imported == SCENARIO_CONTROL_IMPORTS


def test_a_shared_helper_module_is_marked_private_so_it_cannot_pass_for_a_mirror():
    unmarked = [
        _relative(path)
        for path in sorted(TESTS.rglob("*.py"))
        if path.relative_to(TESTS).parts[0] not in FREE_NAMED_HELPER_SUITES
        and not path.name.startswith(("test_", "_"))
        and path.name != "conftest.py"
    ]

    assert unmarked == []
