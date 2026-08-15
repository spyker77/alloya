import ast
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

BALANCE_FIELD = "credit_balance"
PERIOD_DEBIT_FIELD = "period_debit_minor"
STATUS_FIELD = "status"
SUBSCRIPTION_STATUS_ENUM = "SubscriptionStatusEnum"
SUBSCRIPTION_MODEL = "Subscription"


@dataclass(frozen=True)
class Site:
    module: str
    line: int
    snippet: str

    def __str__(self) -> str:
        return f"{self.module}:{self.line}  {self.snippet}"


def _modules() -> list[tuple[str, ast.Module, list[str]]]:
    parsed = []
    for path in sorted(SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        parsed.append((str(path.relative_to(SRC.parent)), ast.parse(source), source.splitlines()))
    return parsed


def _attribute_targets(node: ast.stmt) -> list[ast.Attribute]:
    if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Attribute):
        return [node.target]
    if isinstance(node, ast.Assign):
        return [t for t in node.targets if isinstance(t, ast.Attribute)]
    return []


def _values_kwargs(node: ast.AST, field: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr == "values"):
        return False
    return any(kw.arg == field for kw in node.keywords)


def _writes_to(field: str, skip: "Callable[[ast.AST], bool] | None" = None) -> list[Site]:
    found = []
    for module, tree, lines in _modules():
        for node in ast.walk(tree):
            if skip is not None and skip(node):
                continue
            hit = any(t.attr == field for t in _attribute_targets(node)) or _values_kwargs(node, field)
            if hit:
                found.append(Site(module, node.lineno, lines[node.lineno - 1].strip()))
    return found


def balance_mutation_sites() -> list[Site]:
    return _writes_to(BALANCE_FIELD)


def period_debit_mutation_sites() -> list[Site]:
    def is_zero_reset(node: ast.AST) -> bool:
        return isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == 0

    return _writes_to(PERIOD_DEBIT_FIELD, skip=is_zero_reset)


def _subscription_scoped(node: ast.AST) -> bool:
    for target in _attribute_targets(node):
        base = target.value
        name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
        if "subscription" in name.lower() or name.lower() == "sub":
            return True
    if isinstance(node, ast.Assign | ast.AugAssign):
        value = getattr(node, "value", None)
        if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name):
            return value.value.id == SUBSCRIPTION_STATUS_ENUM
    if isinstance(node, ast.Call):
        return any(isinstance(n, ast.Name) and n.id == SUBSCRIPTION_MODEL for n in ast.walk(node))
    return False


def status_write_sites() -> list[Site]:
    return _writes_to(STATUS_FIELD, skip=lambda n: not _subscription_scoped(n))


def report(sites: list[Site]) -> str:
    return "\n".join(str(s) for s in sites)
