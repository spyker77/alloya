import ast
import importlib
import pkgutil
from pathlib import Path

import pytest
import scripts

BACKEND = Path(__file__).resolve().parents[1]
PACKAGES = ("src", "scripts")
OPS_SCRIPTS = sorted(m.name for m in pkgutil.iter_modules(scripts.__path__))
OPS_SCRIPT_FLOOR = 13


def module_name(path: Path, root: Path, pkg: str) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([pkg, *parts]) if parts else pkg


def ancestors(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts))]


def import_graph() -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for pkg in PACKAGES:
        root = BACKEND / pkg
        for path in root.rglob("*.py"):
            name = module_name(path, root, pkg)
            edges = graph.setdefault(name, set())
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                targets = []
                if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in PACKAGES:
                    targets.append(node.module)
                    targets.extend(f"{node.module}.{a.name}" for a in node.names)
                elif isinstance(node, ast.Import):
                    targets.extend(a.name for a in node.names if a.name.split(".")[0] in PACKAGES)
                for target in targets:
                    edges.add(target)
                    edges.update(ancestors(target))
    for name in list(graph):
        graph[name] = {e for e in graph[name] if e in graph} - {name}
    return graph


def find_cycles() -> list[tuple[str, ...]]:
    graph = import_graph()
    found: list[tuple[str, ...]] = []
    seen: set[frozenset[str]] = set()

    def walk(node: str, stack: list[str], visiting: set[str]) -> None:
        if node in visiting:
            cycle = tuple(stack[stack.index(node) :])
            if frozenset(cycle) not in seen:
                seen.add(frozenset(cycle))
                found.append(cycle)
            return
        if node not in graph:
            return
        visiting.add(node)
        stack.append(node)
        for dep in sorted(graph[node]):
            walk(dep, stack, visiting)
        stack.pop()
        visiting.discard(node)

    for start in sorted(graph):
        walk(start, [], set())
    return found


def test_the_graph_sees_the_whole_backend():
    graph = import_graph()

    assert len(graph) > 300
    assert "src.services.partner" in graph


KNOWN_CYCLIC_SERVICES = frozenset({"src.services.dial"})


def within_one_package(cycle: tuple[str, ...]) -> bool:
    root = min(cycle, key=len)
    return all(module == root or module.startswith(f"{root}.") for module in cycle)


def cyclic_services() -> set[str]:
    intruders = set()
    for cycle in find_cycles():
        if within_one_package(cycle):
            continue
        root = min(cycle, key=len)
        intruders |= {m for m in cycle if m != root and not m.startswith(f"{root}.")}
    return intruders


def test_no_service_joins_the_broker_cycle_beyond_the_known_ones():
    assert cyclic_services() == KNOWN_CYCLIC_SERVICES


@pytest.mark.parametrize("module", sorted(KNOWN_CYCLIC_SERVICES))
def test_each_known_cyclic_service_is_still_cyclic(module):
    assert module in cyclic_services()


def test_the_scan_sees_every_ops_script():
    assert len(OPS_SCRIPTS) >= OPS_SCRIPT_FLOOR


@pytest.mark.parametrize("name", OPS_SCRIPTS)
def test_every_ops_script_still_imports(name):
    importlib.import_module(f"scripts.{name}")
