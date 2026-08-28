import ast
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

BALANCE_FIELD = "credit_balance"
CYCLE_DEBIT_FIELD = "cycle_debit_minor"
CYCLE_ANCHOR_FIELD = "usage_cycle_start"
STATUS_FIELD = "status"
PERIOD_FIELDS = ("current_period_start", "current_period_end")
RENTAL_CLOCK_FIELD = "next_charged_at"
DUNNING_ANCHOR_FIELD = "next_retry_at"
PARTNER_TIER_FIELDS = ("partner_tier", "partner_tier_below_since")
PLAN_MODEL = "BillingPlan"
SUBSCRIPTION_STATUS_ENUM = "SubscriptionStatusEnum"
SUBSCRIPTION_MODEL = "Subscription"


@dataclass(frozen=True)
class Site:
    module: str
    line: int
    snippet: str

    def __str__(self) -> str:
        return f"{self.module}:{self.line}  {self.snippet}"


@cache
def _modules() -> tuple[tuple[str, ast.Module, list[str]], ...]:
    parsed = []
    for path in sorted(SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        parsed.append((str(path.relative_to(SRC.parent)), ast.parse(source), source.splitlines()))
    return tuple(parsed)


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


def skips_nothing(node: ast.AST) -> bool:
    return False


def _writes_to(field: str, skip: "Callable[[ast.AST], bool]") -> list[Site]:
    found = []
    for module, tree, lines in _modules():
        for node in ast.walk(tree):
            if skip(node):
                continue
            hit = any(t.attr == field for t in _attribute_targets(node)) or _values_kwargs(node, field)
            if hit:
                found.append(Site(module, node.lineno, lines[node.lineno - 1].strip()))
    return found


def balance_mutation_sites() -> list[Site]:
    return _writes_to(BALANCE_FIELD, skip=skips_nothing)


def period_debit_mutation_sites() -> list[Site]:
    def is_zero_reset(node: ast.AST) -> bool:
        return isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == 0

    return _writes_to(CYCLE_DEBIT_FIELD, skip=is_zero_reset)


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


def period_write_sites() -> list[Site]:
    return [site for field in PERIOD_FIELDS for site in _writes_to(field, skip=skips_nothing)]


def _clears_it(node: ast.AST) -> bool:
    return isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value is None


def rental_clock_write_sites() -> list[Site]:
    return _writes_to(RENTAL_CLOCK_FIELD, skip=_clears_it)


def dunning_anchor_write_sites() -> list[Site]:
    return _writes_to(DUNNING_ANCHOR_FIELD, skip=_clears_it)


def partner_tier_write_sites() -> list[Site]:
    return [site for field in PARTNER_TIER_FIELDS for site in _writes_to(field, skip=skips_nothing)]


def usage_cycle_write_sites() -> list[Site]:
    return _writes_to(CYCLE_ANCHOR_FIELD, skip=skips_nothing)


def plan_row_write_sites() -> list[Site]:
    found = []
    for module, tree, lines in _modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Name) and func.id in {"insert", "update"}):
                continue
            if any(isinstance(a, ast.Name) and a.id == PLAN_MODEL for a in node.args):
                found.append(Site(module, node.lineno, lines[node.lineno - 1].strip()))
    return found


def report(sites: list[Site]) -> str:
    return "\n".join(str(s) for s in sites)
