import ast
import importlib
import inspect
import re
import textwrap
from dataclasses import fields
from pathlib import Path

import pytest

import tests.e2e
import tests.manual
from src.enums.billing import (
    REVENUE_COST_CATEGORIES,
    VENDOR_SPEND_CATEGORIES,
    CostCategoryEnum,
    PaymentProviderEnum,
)
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.state import CallState, ConversationState
from src.handlers.web_call import WebCallHandler, WebCallState
from src.infrastructure.payments.base import CARD_PROVIDERS, WIRE_PROVIDERS, CardProvider, WireProvider
from src.infrastructure.payments.bepaid import BePaidProvider
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.infrastructure.payments.tbank_business import TBankBusinessProvider
from src.infrastructure.payments.tochka_business import TochkaBusinessProvider
from src.models.assistant import Assistant
from src.schemas.call import AssistantConfigSnapshot
from src.services.knowledge_backends import FakeKnowledgeBackend, KnowledgeBackend, VectorStoreBackend
from tests.handlers._factories import make_call_handler, make_web_handler

MANUAL_DIR = Path(tests.manual.__file__).parent
E2E_SEED = Path(tests.e2e.__file__).parent / "seed.py"
SRC = Path(tests.manual.__file__).parents[2] / "src"
ASSEMBLER = "assemble_system_prompt"

PROMPT_FORWARDERS = {"_caller_bridge.py", "_caller_stream.py", "_retrieval_contract.py"}
SPEECH_STYLE_SENDERS = {"voice_corpus.py"}
REQUIRED_KWARGS = {"TeammateRef": ("specialty",)}
PRODUCTION_LOADERS = {
    "AssistantConfig": "CallService.load_assistant_config() — hand-built config drifts from what a real call carries",
    "ToolClassification": "classify_tools() — hand-built classification skips the writes/unknown split the ledger relies on",
}


def manual_sources() -> list[Path]:
    return sorted(p for p in MANUAL_DIR.rglob("*.py") if not p.name.startswith("test_") and p.name != "__init__.py")


def manual_modules() -> list[str]:
    files = (p for p in MANUAL_DIR.rglob("*.py") if not p.name.startswith("test_") and p.name != "__init__.py")
    return sorted(".".join(p.relative_to(MANUAL_DIR).with_suffix("").parts) for p in files)


def called_name(node: ast.Call) -> str:
    return node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")


@pytest.mark.parametrize("module", manual_modules())
def test_every_manual_harness_still_imports(module):
    importlib.import_module(f"tests.manual.{module}")


def test_realtime_probes_send_the_assembled_prompt():
    senders, handwritten = [], []
    for path in manual_sources():
        if path.name in SPEECH_STYLE_SENDERS:
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        if not any(
            isinstance(node, ast.Dict)
            and any(isinstance(k, ast.Constant) and k.value == "instructions" for k in node.keys)
            for node in ast.walk(tree)
        ):
            continue
        senders.append(path.name)
        if ASSEMBLER not in source and path.name not in PROMPT_FORWARDERS:
            handwritten.append(path.name)

    assert senders
    assert not handwritten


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
            required = REQUIRED_KWARGS[name]
            supplied = {kw.arg for kw in node.keywords}
            missing = set(required) - supplied
            assert not missing


def test_e2e_seed_gives_every_assistant_a_specialty():
    tree = ast.parse(E2E_SEED.read_text(encoding="utf-8"))
    factories = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_assistant"]
    assert factories
    keys = {
        key.value
        for factory in factories
        for node in ast.walk(factory)
        if isinstance(node, ast.Dict)
        for key in node.keys
        if isinstance(key, ast.Constant)
    }
    assert "specialty" in keys


def _mixin_class() -> ast.ClassDef:
    tree = ast.parse((SRC / "handlers/call_helpers/control_plane.py").read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "ControlPlaneMixin")


def _mixin_requirements() -> set[str]:
    cls = _mixin_class()
    defined = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    defined |= {n.target.id for n in cls.body if isinstance(n, ast.AnnAssign) and n.value is not None}
    visitor = _SelfReads()
    for node in cls.body:
        visitor.visit(node)
    return visitor.reads - defined


class _SelfReads(ast.NodeVisitor):
    def __init__(self) -> None:
        self.reads: set[str] = set()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        pass

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.value, ast.Name) and node.value.id == "self":
            self.reads.add(node.attr)
        self.generic_visit(node)


def _leg_provides(path: str, class_name: str) -> set[str]:
    tree = ast.parse((SRC / path).read_text(encoding="utf-8"))
    cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == class_name)
    provided = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    provided |= {n.target.id for n in cls.body if isinstance(n, ast.AnnAssign)}
    provided |= {t.id for n in cls.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)}
    for node in ast.walk(cls):
        is_self_write = (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and isinstance(getattr(node, "ctx", None), ast.Store)
        )
        if is_self_write:
            provided.add(node.attr)
    return provided


@pytest.mark.parametrize(
    ("path", "class_name"),
    [("handlers/call.py", "CallWebSocketHandler"), ("handlers/web_call.py", "WebCallHandler")],
    ids=["telephony", "web"],
)
def test_every_leg_satisfies_the_control_plane_contract(path, class_name):
    missing = _mixin_requirements() - _leg_provides(path, class_name)
    assert not missing


def test_the_control_plane_touches_no_state_field_one_leg_lacks():
    cls = _mixin_class()
    aliased = [
        ast.unparse(n) for n in ast.walk(cls) if isinstance(n, ast.Assign) and ast.unparse(n.value) == "self.state"
    ]
    assert not aliased
    touched = {
        n.attr
        for n in ast.walk(cls)
        if isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Attribute)
        and n.value.attr == "state"
        and isinstance(n.value.value, ast.Name)
        and n.value.value.id == "self"
    }
    drifted = touched - {f.name for f in fields(ConversationState)}
    assert not drifted


@pytest.mark.parametrize(("leg", "state"), [("telephony", CallState), ("web", WebCallState)], ids=["telephony", "web"])
def test_every_leg_state_is_a_slotted_conversation_state(leg, state):
    assert issubclass(state, ConversationState)
    assert "__dict__" not in vars(state)


DASHBOARDS = Path(tests.manual.__file__).parents[3] / "observability"


def _declared_instruments() -> set[str]:
    tree = ast.parse((SRC / "handlers/call_helpers/metrics.py").read_text(encoding="utf-8"))
    return {
        node.args[0].value.replace(".", "_")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", "") == "create_histogram"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }


@pytest.mark.parametrize("name", ["dashboards.md", "dashboards/voice-pipeline.json"])
def test_dashboards_only_chart_metrics_the_code_emits(name):
    referenced = set(re.findall(r"voice_turn_[a-z_]+", (DASHBOARDS / name).read_text(encoding="utf-8")))
    declared = _declared_instruments()
    dangling = {m for m in referenced if not any(m.startswith(d) for d in declared)}
    assert not dangling


def test_the_call_config_loader_drops_no_stored_assistant_field():
    tree = ast.parse((SRC / "services/call.py").read_text(encoding="utf-8"))
    loader = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "load_assistant_config"
    )
    passed = {
        kw.arg
        for node in ast.walk(loader)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "AssistantConfigSnapshot"
        for kw in node.keywords
        if kw.arg
    }
    stored = ({c.name for c in Assistant.__table__.columns} & set(AssistantConfigSnapshot.model_fields)) | {
        "raw_system_prompt"
    }
    dropped = stored - passed
    assert not dropped


SEAMS = [
    ("card-provider", CardProvider, (CloudPaymentsProvider, BePaidProvider)),
    ("wire-provider", WireProvider, (TBankBusinessProvider, TochkaBusinessProvider)),
    ("knowledge-backend", KnowledgeBackend, (FakeKnowledgeBackend, VectorStoreBackend)),
]


@pytest.mark.parametrize(("seam", "protocol", "impls"), SEAMS, ids=[row[0] for row in SEAMS])
def test_every_implementation_satisfies_the_seam_it_is_handed_to(seam, protocol, impls):
    for impl in impls:
        missing = sorted(m for m in protocol.__protocol_attrs__ if not hasattr(impl, m))
        assert not missing


def test_every_payment_provider_is_classified_into_exactly_one_role():
    card, wire = set(CARD_PROVIDERS), set(WIRE_PROVIDERS)
    assert not card & wire
    unclassified = set(PaymentProviderEnum) - card - wire
    assert not unclassified


@pytest.mark.parametrize(
    ("handler_class", "factory"),
    [(CallWebSocketHandler, make_call_handler), (WebCallHandler, make_web_handler)],
    ids=lambda value: getattr(value, "__name__", str(value)),
)
def test_the_handler_factory_sets_every_attribute_production_does(handler_class, factory):
    source = textwrap.dedent(inspect.getsource(handler_class.__init__))
    produced = {
        target.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self"
    }

    built = factory()
    missing = {name for name in produced if not hasattr(built, name)}

    assert not missing


def test_every_cost_category_is_wired_somewhere_in_src():
    src_root = Path(inspect.getfile(CostCategoryEnum)).parent.parent
    referenced: set[str] = set()
    for path in src_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "CostCategoryEnum"
            ):
                referenced.add(node.attr)

    planned = {"TELEPHONY_SMS", "CALL_LABELING"}
    missing = {member.name for member in CostCategoryEnum} - referenced - planned
    assert not missing


def test_every_cost_category_declares_whether_it_is_spend_or_revenue():
    assert set(CostCategoryEnum) == VENDOR_SPEND_CATEGORIES | REVENUE_COST_CATEGORIES
    assert not (VENDOR_SPEND_CATEGORIES & REVENUE_COST_CATEGORIES)


def _unfiltered_cost_aggregates(source: str) -> list[int]:
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    offenders = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "sum"
            and "CostEvent.amount_minor" in ast.unparse(node)
        ):
            continue
        scope = parents.get(node)
        while scope is not None and not isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef | ast.Module):
            scope = parents.get(scope)
        bindings = {
            target.id: assignment.value
            for assignment in ast.walk(scope or tree)
            if isinstance(assignment, ast.Assign) and isinstance(assignment.value, ast.List | ast.Tuple)
            for target in assignment.targets
            if isinstance(target, ast.Name) and assignment.lineno < node.lineno
        }
        ancestor = parents.get(node)
        while ancestor is not None:
            if (
                isinstance(ancestor, ast.Call)
                and isinstance(ancestor.func, ast.Attribute)
                and ancestor.func.attr == "where"
            ):
                predicates = [
                    ast.unparse(
                        bindings.get(predicate.value.id, predicate)
                        if isinstance(predicate, ast.Starred) and isinstance(predicate.value, ast.Name)
                        else predicate
                    )
                    for predicate in ancestor.args
                ]
                if any("CostEvent.category.in_(" in text or "CostEvent.category ==" in text for text in predicates):
                    break
            ancestor = parents.get(ancestor)
        if ancestor is None:
            offenders.append(node.lineno)
    return offenders


@pytest.mark.parametrize("predicate", ["CostEvent.category == category", "CostEvent.category.in_(categories)"])
def test_cost_aggregate_guard_accepts_both_category_predicate_forms(predicate):
    source = f"query = select(func.sum(CostEvent.amount_minor)).where({predicate})"
    assert _unfiltered_cost_aggregates(source) == []
    assert _unfiltered_cost_aggregates("query = select(func.sum(CostEvent.amount_minor))") == [1]
    assert _unfiltered_cost_aggregates(f"{source}\nother = select(func.sum(CostEvent.amount_minor))") == [2]
    assert (
        _unfiltered_cost_aggregates(
            f"filters = [{predicate}]\nquery = select(func.sum(CostEvent.amount_minor)).where(*filters)"
        )
        == []
    )
    assert _unfiltered_cost_aggregates(
        f"filters = [{predicate}]\nquery = select(func.sum(CostEvent.amount_minor))"
    ) == [2]


def test_no_aggregate_sums_cost_events_without_filtering_by_category():
    src_root = Path(inspect.getfile(CostCategoryEnum)).parent.parent
    aggregates: list[str] = []
    offenders: list[str] = []
    for path in src_root.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        unfiltered = _unfiltered_cost_aggregates(source)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "sum"):
                continue
            summed = ast.unparse(node)
            if "CostEvent.amount_minor" not in summed:
                continue
            where = f"{path.relative_to(src_root)}:{node.lineno}"
            aggregates.append(where)
            if node.lineno in unfiltered:
                offenders.append(where)

    assert aggregates
    assert offenders == []


REFRESH_EXEMPT_RECHECKS = {("payment.py", "_apply_refund")}
LOCK_CHOKEPOINT = "infrastructure/db.py"


def raw_lock_sites() -> list[str]:
    src_root = Path(inspect.getfile(CostCategoryEnum)).parent.parent
    raw = []
    for path in src_root.rglob("*.py"):
        rel = str(path.relative_to(src_root))
        raw.extend(
            f"{rel}:{node.lineno}"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Attribute) and node.func.attr == "with_for_update")
                or any(kw.arg == "with_for_update" for kw in node.keywords)
            )
        )
    return raw


def locking_recheck_sites() -> list[tuple[str, str, int, bool]]:
    src_root = Path(inspect.getfile(CostCategoryEnum)).parent.parent
    sites: list[tuple[str, str, int, bool]] = []
    for path in src_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            for node in ast.walk(fn):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                if node.func.id not in ("lock_rows", "lock_and_refresh"):
                    continue
                locked = ast.unparse(node)
                entity = re.search(r"select\((\w+)\)", locked)
                if entity is None:
                    continue
                unlocked_earlier = any(
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name)
                    and n.func.id == "select"
                    and n.lineno < node.lineno
                    and f"select({entity.group(1)})" in ast.unparse(n)
                    and not any(
                        isinstance(o, ast.Call)
                        and isinstance(o.func, ast.Name)
                        and o.func.id in ("lock_rows", "lock_and_refresh")
                        and o.lineno == n.lineno
                        for o in ast.walk(fn)
                    )
                    for n in ast.walk(fn)
                )
                if unlocked_earlier:
                    sites.append((path.name, fn.name, node.lineno, node.func.id == "lock_and_refresh"))
    return sites


def test_row_locks_only_happen_inside_the_chokepoint():
    raw = [site for site in raw_lock_sites() if not site.startswith(LOCK_CHOKEPOINT)]

    assert raw_lock_sites()
    assert raw == []


def test_every_locking_recheck_refreshes_from_the_database():
    sites = locking_recheck_sites()
    stale = [(f, fn, ln) for f, fn, ln, refreshed in sites if not refreshed and (f, fn) not in REFRESH_EXEMPT_RECHECKS]

    assert sites
    assert stale == []


WALL_CLOCK_WAITS = {
    ("clock.py", "wait"),
    ("cascade.py", "synthesize"),
    ("handover_transcript.py", "_pump"),
    ("livekit_bridge.py", "playout_watch"),
    ("livekit_dispatcher.py", "keep_dispatch_rule_reconciled"),
    ("livekit_dispatcher.py", "drain"),
    ("shutdown.py", "graceful_shutdown"),
}


class WallClockSleeps(ast.NodeVisitor):
    def __init__(self, filename: str) -> None:
        self.filename = filename
        self.functions: list[str] = []
        self.sites: list[tuple[str, str]] = []

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.functions.append(node.name)
        self.generic_visit(node)
        self.functions.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        delay = node.args[0] if node.args else None
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "sleep"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "asyncio"
            and not (isinstance(delay, ast.Constant) and delay.value == 0)
        ):
            self.sites.append((self.filename, self.functions[-1] if self.functions else "<module>"))
        self.generic_visit(node)


def test_conversation_timers_wait_on_the_conversation_clock():
    handlers_root = Path(inspect.getfile(ConversationClock)).parents[1]
    sites: list[tuple[str, str]] = []
    for path in handlers_root.rglob("*.py"):
        visitor = WallClockSleeps(path.name)
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        sites.extend(visitor.sites)

    assert ("clock.py", "wait") in sites
    assert [site for site in sites if site not in WALL_CLOCK_WAITS] == []
