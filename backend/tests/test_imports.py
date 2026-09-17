import ast
import importlib
import pkgutil
from collections import Counter
from functools import cache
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


@cache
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


def strongly_connected(graph: dict[str, set[str]]) -> dict[str, int]:
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    component: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    counter = 0
    groups = 0
    for root in sorted(graph):
        if root in index:
            continue
        work: list[tuple[str, list[str]]] = [(root, sorted(graph[root]))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, pending = work[-1]
            if pending:
                dep = pending.pop()
                if dep not in index:
                    index[dep] = low[dep] = counter
                    counter += 1
                    stack.append(dep)
                    on_stack.add(dep)
                    work.append((dep, sorted(graph[dep])))
                elif dep in on_stack:
                    low[node] = min(low[node], index[dep])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component[member] = groups
                    if member == node:
                        break
                groups += 1
    return component


def cycles_in(graph: dict[str, set[str]]) -> list[tuple[str, ...]]:
    component = strongly_connected(graph)
    sizes = Counter(component.values())
    found: list[tuple[str, ...]] = []
    seen: set[frozenset[str]] = set()

    def walk(node: str, stack: list[str], visiting: set[str], group: int) -> None:
        if node in visiting:
            cycle = tuple(stack[stack.index(node) :])
            if frozenset(cycle) not in seen:
                seen.add(frozenset(cycle))
                found.append(cycle)
            return
        visiting.add(node)
        stack.append(node)
        for dep in sorted(graph[node]):
            if component[dep] == group:
                walk(dep, stack, visiting, group)
        stack.pop()
        visiting.discard(node)

    for start in sorted(graph):
        group = component[start]
        if sizes[group] > 1 or start in graph[start]:
            walk(start, [], set(), group)
    return found


@cache
def find_cycles() -> list[tuple[str, ...]]:
    return cycles_in(import_graph())


def test_the_graph_sees_the_whole_backend():
    graph = import_graph()

    assert len(graph) > 300
    assert "src.services.partner" in graph


SYNTHETIC_GRAPH = {
    "pair.one": {"pair.two", "chain.head"},
    "pair.two": {"pair.one", "chain.head"},
    "chain.head": {"chain.tail"},
    "chain.tail": {"chain.head"},
    "self.only": {"self.only"},
    "acyclic.caller": {"acyclic.callee"},
    "acyclic.callee": set(),
    "nested.top": {"nested.middle"},
    "nested.middle": {"nested.top", "nested.bottom"},
    "nested.bottom": {"nested.top"},
}
SYNTHETIC_CYCLES = [
    {"pair.one", "pair.two"},
    {"chain.head", "chain.tail"},
    {"self.only"},
    {"nested.top", "nested.middle"},
    {"nested.top", "nested.middle", "nested.bottom"},
]


def test_the_cycle_search_finds_every_simple_cycle_and_nothing_else():
    found = cycles_in(SYNTHETIC_GRAPH)

    assert sorted(sorted(cycle) for cycle in found) == sorted(sorted(cycle) for cycle in SYNTHETIC_CYCLES)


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
