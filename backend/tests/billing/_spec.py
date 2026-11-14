import ast
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
TESTS = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
PAYMENTS_PACKAGE = "src/infrastructure/payments"
WIRE_PROTOCOL = "WireProvider"
WIRE_ACTION_METHODS = ("get_sbp_status", "get_invoice_status")
WIRE_CAPABILITY_METHODS = ("polls_channel",)

BALANCE_FIELD = "credit_balance"
CYCLE_DEBIT_FIELD = "cycle_debit_minor"
CYCLE_FIELDS = ("usage_cycle_start", "cycle_bundle_credit_seconds")
STATUS_FIELD = "status"
PERIOD_FIELDS = ("current_period_start", "current_period_end", "previous_plan_id", "previous_plan")
RENTAL_CLOCK_FIELD = "next_charged_at"
RENTAL_ANCHOR_FIELD = "rental_anchor_day"
DUNNING_ANCHOR_FIELD = "next_retry_at"
PENDING_CHANGE_FIELDS = ("pending_plan_id",)
LIVE_PLAN_FIELDS = ("plan_id", "plan")
PREPAID_SETTLERS = ("preserve_prepaid_terms", "clear_prepaid_terms")
MONEY_PRIMITIVES = ("create_subscription", "PaymentService", "apply_balance_delta", "Subscription")
DUNNING_PROGRESS_FIELD = "dunning_attempts"
PARTNER_TIER_FIELDS = ("partner_tier", "partner_tier_below_since")
PARTNER_CLOSE_FIELD = "partner_closed_through"
BLOCKING_STATES = (
    ("reconciliation_required", "observe_bank_receipt", "resolve_receipt_review"),
    ("reconciliation_required", "_handle_payment_succeeded", "resolve_payment_review"),
    ("access_suspended_at", "suspend_access", "restore_access"),
    ("entitlement_hold_until", "hold_entitlement", "clear_entitlement_hold"),
    ("suspended_until", "suspend_workspace_rented_phones", "revive_suspended_phones"),
    ("obligations_resolved_at", "refresh_archive_obligations", "resolve_archive_obligations"),
)
PLAN_MODEL = "BillingPlan"
SUBSCRIPTION_STATUS_ENUM = "SubscriptionStatusEnum"
SUBSCRIPTION_MODEL = "Subscription"
PHONE_STATUS_CHOKEPOINT = "src/services/phone_number_state.py"
INTEGRATION_STATUS_CHOKEPOINT = "src/services/integration_state.py"
PHONE_STATUS_ENUM = "PhoneNumberStatusEnum"
PHONE_MODEL = "PhoneNumber"
INTEGRATION_MODEL = "IntegrationConnection"
INTEGRATION_STATUS_CREATION_SITES = {
    "src/services/integration.py::create_connection": "первое подключение — строка рождается ACTIVE, это не переход",
    "src/services/integration.py::install_from_marketplace": "upsert из маркетплейса вставляет ACTIVE; переход стамповывается после перечитывания строки",
}
INTEGRATION_STATUS_ENUM = "IntegrationStatusEnum"


@dataclass(frozen=True)
class Site:
    module: str
    line: int
    snippet: str
    func: str | None = None
    subject: str = ""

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


def _conflict_set_keys(node: ast.AST, field: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    for keyword in node.keywords:
        if keyword.arg != "set_" or not isinstance(keyword.value, ast.Dict):
            continue
        if any(isinstance(k, ast.Constant) and k.value == field for k in keyword.value.keys):
            return True
    return False


def skips_nothing(node: ast.AST) -> bool:
    return False


def _enclosing_function(tree: ast.AST, lineno: int) -> str | None:
    candidates = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= lineno <= (node.end_lineno or 0)
    ]
    return max(candidates, key=lambda node: node.lineno).name if candidates else None


def _subject_of(node: ast.AST) -> str:
    targets = _attribute_targets(node)
    if targets and isinstance(targets[0].value, ast.Name):
        return targets[0].value.id
    if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Name):
        return node.args[0].id
    return ""


def _sites_where(matches: "Callable[[ast.AST], bool]") -> list[Site]:
    return [
        Site(
            module,
            node.lineno,
            lines[node.lineno - 1].strip(),
            _enclosing_function(tree, node.lineno),
            _subject_of(node),
        )
        for module, tree, lines in _modules()
        for node in ast.walk(tree)
        if matches(node)
    ]


def _writes_to(field: str, skip: "Callable[[ast.AST], bool]") -> list[Site]:
    def matches(node: ast.AST) -> bool:
        if skip(node):
            return False
        return (
            any(t.attr == field for t in _attribute_targets(node))
            or _values_kwargs(node, field)
            or _conflict_set_keys(node, field)
        )

    return _sites_where(matches)


def dunning_progress_mutation_sites() -> list[Site]:
    def is_zero_reset(node: ast.AST) -> bool:
        return isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == 0

    return _writes_to(DUNNING_PROGRESS_FIELD, skip=is_zero_reset)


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


def pending_change_write_sites() -> list[Site]:
    return [site for field in PENDING_CHANGE_FIELDS for site in _writes_to(field, skip=skips_nothing)]


def live_plan_write_sites() -> list[Site]:
    def not_a_subscription(node: ast.AST) -> bool:
        return not _scoped_to(node, ("subscription", "sub", "existing"), SUBSCRIPTION_STATUS_ENUM, SUBSCRIPTION_MODEL)

    return _deduped([site for field in LIVE_PLAN_FIELDS for site in _writes_to(field, skip=not_a_subscription)])


def unsettled_live_plan_writes() -> list[Site]:
    decided = {
        (module, _enclosing_function(tree, node.lineno), _subject_of(node))
        for module, tree, _ in _modules()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PREPAID_SETTLERS
    }
    return [site for site in live_plan_write_sites() if (site.module, site.func, site.subject) not in decided]


def money_test_modules() -> list[str]:
    found = []
    for path in sorted(TESTS.rglob("test_*.py")):
        names = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
        if names & set(MONEY_PRIMITIVES):
            found.append(str(path.relative_to(TESTS.parent)))
    return found


def _clears_it(node: ast.AST) -> bool:
    return isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value is None


def rental_clock_write_sites() -> list[Site]:
    return _writes_to(RENTAL_CLOCK_FIELD, skip=_clears_it)


def rental_anchor_write_sites() -> list[Site]:
    return _writes_to(RENTAL_ANCHOR_FIELD, skip=_clears_it)


def dunning_anchor_write_sites() -> list[Site]:
    return _writes_to(DUNNING_ANCHOR_FIELD, skip=_clears_it)


def partner_tier_write_sites() -> list[Site]:
    return [site for field in PARTNER_TIER_FIELDS for site in _writes_to(field, skip=skips_nothing)]


def partner_close_write_sites() -> list[Site]:
    return _writes_to(PARTNER_CLOSE_FIELD, skip=skips_nothing)


def usage_cycle_write_sites() -> list[Site]:
    return [site for field in CYCLE_FIELDS for site in _writes_to(field, skip=skips_nothing)]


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
                found.append(
                    Site(module, node.lineno, lines[node.lineno - 1].strip(), _enclosing_function(tree, node.lineno))
                )
    return found


def discarded_cancellation_release_sites() -> list[Site]:
    def matches(node: ast.AST) -> bool:
        if not isinstance(node, ast.Expr):
            return False
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        if not isinstance(call, ast.Call):
            return False
        name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
        return name == "cancel_subscription"

    return _sites_where(matches)


def report(sites: list[Site]) -> str:
    return "\n".join(str(s) for s in sites)


def _class_methods(node: ast.ClassDef) -> set[str]:
    return {n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _classes(root: Path, prefix: Path):
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ClassDef):
                yield str(path.relative_to(prefix)), node, lines


def wire_provider_stand_ins() -> list[Site]:
    found = []
    for module, node, lines in _classes(TESTS, TESTS.parent):
        defined = _class_methods(node)
        if not defined & set(WIRE_ACTION_METHODS):
            continue
        if set(WIRE_CAPABILITY_METHODS) <= defined:
            continue
        found.append(Site(module, node.lineno, lines[node.lineno - 1].strip()))
    return found


def wire_protocol_methods() -> set[str]:
    for _, node, _ in _classes(SRC / "infrastructure" / "payments", SRC.parent):
        if node.name == WIRE_PROTOCOL:
            return _class_methods(node)
    raise AssertionError(WIRE_PROTOCOL)


def _deduped(sites: list[Site]) -> list[Site]:
    return sorted({(s.module, s.line): s for s in sites}.values(), key=lambda s: (s.module, s.line))


def _scoped_to(node: ast.AST, hints: tuple[str, ...], enum_name: str, model: str) -> bool:
    for target in _attribute_targets(node):
        base = target.value
        name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
        if any(hint in name.lower() for hint in hints):
            return True
    if isinstance(node, ast.Assign | ast.AugAssign):
        value = getattr(node, "value", None)
        if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name):
            return value.value.id == enum_name
    if isinstance(node, ast.Call):
        return any(isinstance(n, ast.Name) and n.id == model for n in ast.walk(node))
    return False


def conflict_status_update_sites() -> list[Site]:
    return _deduped(_sites_where(lambda node: _conflict_set_keys(node, STATUS_FIELD)))


def phone_status_mutation_sites() -> list[Site]:
    def not_a_phone(node: ast.AST) -> bool:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "values":
            owner = node.func.value
            if isinstance(owner, ast.Call) and isinstance(owner.func, ast.Name) and owner.func.id == "insert":
                return True
        return not _scoped_to(node, ("phone",), PHONE_STATUS_ENUM, PHONE_MODEL)

    return _deduped(_writes_to(STATUS_FIELD, skip=not_a_phone))


def integration_status_mutation_sites() -> list[Site]:
    def not_a_connection(node: ast.AST) -> bool:
        return not _scoped_to(node, ("connection", "conn"), INTEGRATION_STATUS_ENUM, INTEGRATION_MODEL)

    return _deduped(_writes_to(STATUS_FIELD, skip=not_a_connection))


def _functions_writing(field: str) -> set[str]:
    writers: set[str] = set()
    for _module, tree, _lines in _modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for sub in ast.walk(node):
                if any(t.attr == field for t in _attribute_targets(sub)):
                    writers.add(node.name)
    return writers


def _called_outside(function: str, owner: str) -> list[str]:
    callers: list[str] = []
    trees = [(module, tree) for module, tree, _lines in _modules()]
    trees.extend(
        (str(path.relative_to(SCRIPTS.parent.parent)), ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(SCRIPTS.glob("*.py"))
    )
    for module, tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name != function:
                continue
            enclosing = next(
                (
                    parent.name
                    for parent in ast.walk(tree)
                    if isinstance(parent, ast.FunctionDef | ast.AsyncFunctionDef)
                    and any(child is node for child in ast.walk(parent))
                ),
                None,
            )
            if enclosing != owner:
                callers.append(f"{module}::{enclosing or '<module>'}")
    return callers
