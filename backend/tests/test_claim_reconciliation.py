import ast
import importlib
import inspect
import pkgutil
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent

import src.ai.agents as agents_package
from src.ai.agents.post_call_agent import INSTRUCTIONS, ExtractedData
from src.ai.conversation_turn import ConversationTurn

SRC = Path(__file__).resolve().parents[1] / "src"


@dataclass(frozen=True)
class Reconciled:
    reconciler: str
    applied_in: str
    why: str


RECONCILED = {
    ("ExtractedCallback", "request_turn"): Reconciled(
        "src.ai.agents.callback_extract_agent:callback_output_valid",
        "src.handlers.call_helpers.control_plane:ControlPlaneMixin._cp_extract_callback_time",
        "a missing, out-of-range or non-caller source cannot authorize a callback or its cancellation",
    ),
    ("ControlDecision", "target_index"): Reconciled(
        "src.ai.control:roster_target",
        "src.ai.control:decide_action",
        "an out-of-range seat number stays put instead of routing",
    ),
    ("TeamSelection", "target_index"): Reconciled(
        "src.ai.control:roster_target",
        "src.ai.control:decide_route",
        "an unavailable destination fails selection before generation or handoff",
    ),
    ("ExtractedCallback", "datetime_iso"): Reconciled(
        "src.utils.time_utils:parse_local_future_iso",
        "src.handlers.call_helpers.control_plane:ControlPlaneMixin._cp_callback_terms",
        "a past or unparsable time books nothing, on the fire path and on the consented hang-up path alike",
    ),
    ("ExtractedCallback", "phone"): Reconciled(
        "src.ai.grounding:digits_the_caller_said",
        "src.handlers.call_helpers.control_plane:ControlPlaneMixin._cp_dictated_callback_number",
        "a number the caller never spoke is never dialled, and a wrong shape sends them back to redictate it",
    ),
    ("MoodPoint", "caller_turn_index"): Reconciled(
        "src.ai.call_analyst:reconcile_mood_curve",
        "src.ai.call_analyst:analyze_post_call",
        "a point naming a turn the call never had is dropped",
    ),
    ("PostCallAnalysis", "extracted_data"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "a value no single turn contains is dropped",
    ),
    ("PostCallAnalysis", "conclusions"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "report prose comes from actual turns and separate platform results, never model completion text",
    ),
    ("CallConclusion", "caller_turn"): Reconciled(
        "src.ai.call_analyst:_quote_event",
        "src.ai.call_analyst:reconcile_conclusions",
        "a missing or non-caller source cannot supply the caller's words",
    ),
    ("CallConclusion", "answer_turn"): Reconciled(
        "src.ai.call_analyst:_quote_event",
        "src.ai.call_analyst:reconcile_conclusions",
        "an informational answer must select a real later assistant turn",
    ),
    ("CallConclusion", "caller_excerpt"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "question identity requires a meaningful exact excerpt with one occurrence in the selected caller turn",
    ),
    ("ExtractedData", "callback_time"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("ExtractedData", "appointment_time"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("ExtractedData", "appointment_type"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("ExtractedData", "email"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("ExtractedData", "promised_payment_amount"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("FraudResult", "evidence_quote"): Reconciled(
        "src.ai.fraud_detection:grounded_quote",
        "src.ai.fraud_detection:classify_fraud",
        "a quote no assistant turn holds is blanked before ops sees it",
    ),
    ("FraudResult", "categories"): Reconciled(
        "src.enums.fraud:FraudCategoryEnum",
        "src.ai.agents.fraud_agent:FraudResult.keep_only_known_labels",
        "an off-taxonomy label is dropped, never allowed to void the verdict",
    ),
    ("QualifierLink", "fact_line"): Reconciled(
        "src.ai.agents.kb_qualifier_agent:usable_link",
        "src.ai.agents.kb_qualifier_agent:usable_link",
        "a line number outside the document is dropped",
    ),
    ("QualifierLink", "qualifier_line"): Reconciled(
        "src.ai.agents.kb_qualifier_agent:usable_link",
        "src.ai.agents.kb_qualifier_agent:usable_link",
        "a line number outside the document is dropped",
    ),
    ("ReflectionResult", "lapse_turn"): Reconciled(
        "src.ai.agents.reflection_agent:validate_evidence",
        "src.ai.agents.reflection_agent:validate_evidence",
        "an out-of-range or wrong-speaker turn is retried, not stored",
    ),
    ("Guideline", "excerpt_turn_indices"): Reconciled(
        "src.ai.agents.reflection_agent:validate_evidence",
        "src.ai.agents.reflection_agent:validate_evidence",
        "an out-of-range excerpt is retried, not stored",
    ),
    ("ToolIntent", "tool_name"): Reconciled(
        "src.handlers.call_helpers.readback:offered_tool",
        "src.handlers.call_helpers.control_plane:ControlPlaneMixin._cp_select_and_run_read_tool",
        "a tool this assistant was never offered is never dispatched",
    ),
    ("ToolIntent", "arguments"): Reconciled(
        "src.handlers.call_helpers.readback:missing_readbacks",
        "src.handlers.call_helpers.tool_dispatch:ToolDispatcher._guard_write",
        "a write whose values were never read back aloud is held",
    ),
}

UNRECONCILED = {
    ("DedupVerdict", "duplicate_of"): (
        "an index into the existing-guideline list that self_improve.py only ever tests for None "
        "and logs — never dereferenced, so a wrong value costs one log line"
    ),
}

UNRECONCILED_BASELINE = {("DedupVerdict", "duplicate_of")}

JUDGEMENTS = {
    ("ConversationTurn", "action"),
    ("ConversationTurn", "actions"),
    ("ConversationTurn", "intent"),
    ("ConversationTurn", "speech"),
    ("CallEnding", "finished"),
    ("ControlDecision", "action"),
    ("ControlDecision", "confidence"),
    ("ControlDecision", "reason"),
    ("ControlDecision", "intent"),
    ("IntentDecision", "intent"),
    ("IntentDecision", "confidence"),
    ("ControlDecision", "actions"),
    ("ControlDecision", "pending_actions"),
    ("DedupVerdict", "reasoning"),
    ("DerivedSpecialty", "specialty"),
    ("ExtractedCallback", "asap"),
    ("ExtractedCallback", "request_state"),
    ("ExtractedCallback", "destination"),
    ("ExtractedCallback", "notes"),
    ("FraudResult", "risk_level"),
    ("FraudResult", "risk_score"),
    ("FraudResult", "rationale"),
    ("Guideline", "guideline"),
    ("Guideline", "reason"),
    ("KbAnswerVerdict", "kind"),
    ("MoodPoint", "score"),
    ("CallConclusion", "kind"),
    ("PostCallAnalysis", "sentiment"),
    ("PostCallAnalysis", "sentiment_score"),
    ("PostCallAnalysis", "mood_curve"),
    ("PostCallAnalysis", "outcome"),
    ("QualifierLinks", "links"),
    ("ReflectionResult", "guidelines"),
}


def _nested_models(model: type[BaseModel]) -> set[type[BaseModel]]:
    found = {model}
    for field in model.model_fields.values():
        for candidate in (field.annotation, *getattr(field.annotation, "__args__", ())):
            for inner in (candidate, *getattr(candidate, "__args__", ())):
                if isinstance(inner, type) and issubclass(inner, BaseModel) and inner not in found:
                    found |= _nested_models(inner)
    return found


def structured_output_fields() -> set[tuple[str, str]]:
    fields = {(ConversationTurn.__name__, name) for name in ConversationTurn.model_fields}
    for module in pkgutil.iter_modules(agents_package.__path__):
        imported = importlib.import_module(f"{agents_package.__name__}.{module.name}")
        for value in vars(imported).values():
            if not isinstance(value, Agent):
                continue
            output = value.output_type
            if not (isinstance(output, type) and issubclass(output, BaseModel)):
                continue
            for model in _nested_models(output):
                fields |= {(model.__name__, name) for name in model.model_fields}
    return fields


def test_every_structured_output_field_is_classified_as_a_judgement_or_a_reconciled_claim():
    found = structured_output_fields()

    assert found
    classified = JUDGEMENTS | set(RECONCILED) | set(UNRECONCILED)
    assert found - classified == set()
    assert classified - found == set()


def test_the_unreconciled_claim_list_only_shrinks():
    assert set(UNRECONCILED) <= UNRECONCILED_BASELINE


def _resolve(path: str):
    module_name, _, dotted = path.partition(":")
    target = importlib.import_module(module_name)
    for part in dotted.split("."):
        target = getattr(target, part)
    return target


@pytest.mark.parametrize("model_field", sorted(RECONCILED), ids=lambda f: f"{f[0]}.{f[1]}")
def test_the_named_reconciler_exists_and_still_runs_where_the_claim_is_used(model_field):
    entry = RECONCILED[model_field]
    symbol = entry.reconciler.rpartition(":")[2].rpartition(".")[2]

    _resolve(entry.reconciler)
    source = inspect.getsource(_resolve(entry.applied_in))

    assert symbol in source
    assert entry.why.strip()


def test_no_agent_defined_outside_the_agents_package_escapes_the_registry():
    stray = [
        f"{path.relative_to(SRC.parent)}:{node.lineno}"
        for path in sorted((SRC / "ai").rglob("*.py"))
        if path.parent.name != "agents"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Agent"
    ]

    assert stray == []


def test_every_extracted_field_is_named_in_the_prompt_that_asks_for_it():
    missing = [name for name in ExtractedData.model_fields if name not in INSTRUCTIONS]

    assert missing == []
