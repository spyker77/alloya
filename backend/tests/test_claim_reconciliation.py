import ast
import importlib
import inspect
import pkgutil
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, ToolOutput

import src.ai.agents as agents_package
from src.ai.agents.post_call_agent import INSTRUCTIONS, SpokenFacts
from src.ai.conversation_turn import ConversationTurn

SRC = Path(__file__).resolve().parents[1] / "src"


@dataclass(frozen=True)
class Reconciled:
    reconciler: str
    applied_in: str
    why: str


RECONCILED = {
    ("DedupVerdict", "duplicate_of"): Reconciled(
        "src.ai.self_improve:reconcile_duplicate_index",
        "src.ai.self_improve:_is_semantic_duplicate",
        "only a reference to an existing rule can discard a candidate; invalid references keep it without retry",
    ),
    ("TranscriptCallback", "request_turn"): Reconciled(
        "src.ai.agents.callback_extract_agent:callback_output_valid",
        "src.ai.agents.callback_extract_agent:validate_callback_source",
        "a missing, out-of-range or non-caller source cannot authorize a callback or its cancellation",
    ),
    ("TeamSelection", "target_index"): Reconciled(
        "src.ai.control:roster_target",
        "src.ai.control:decide_route",
        "an unavailable destination fails selection before generation or handoff",
    ),
    ("TranscriptCallback", "datetime_iso"): Reconciled(
        "src.utils.time_utils:parse_local_future_iso",
        "src.handlers.call_helpers.control_plane:ControlPlaneMixin._cp_callback_terms",
        "a past or unparsable time books nothing, on the fire path and on the consented hang-up path alike",
    ),
    ("TranscriptCallback", "phone"): Reconciled(
        "src.ai.grounding:digits_the_caller_said",
        "src.handlers.call_helpers.control_plane:ControlPlaneMixin._cp_dictated_callback_number",
        "a number the caller never spoke is never dialled, and a wrong shape sends them back to redictate it",
    ),
    ("PostCallAnalysis", "mood_curve"): Reconciled(
        "src.ai.call_analyst:reconcile_mood_curve",
        "src.ai.call_analyst:analyze_post_call",
        "explicit caller indices are reconciled; scores remain model judgments, not verified acoustic measurements",
    ),
    ("MoodPoint", "caller_turn_index"): Reconciled(
        "src.ai.call_analyst:reconcile_mood_curve",
        "src.ai.call_analyst:analyze_post_call",
        "unknown or duplicate caller references are dropped before mood points reach persistence",
    ),
    ("PostCallAnalysis", "extracted_data"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "a value no single turn contains is dropped",
    ),
    ("PostCallAnalysis", "requested_operations"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "only independently matched operations can cover the number of writes the caller requested",
    ),
    ("PostCallAnalysis", "conclusions"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "source references bind narrative goals; action results come from separate platform receipts",
    ),
    ("PostCallAnalysis", "no_connection"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "a no-contact explanation cannot replace recorded actions or a different reconciled outcome",
    ),
    ("NoConnectionEvidence", "caller_turn"): Reconciled(
        "src.ai.call_analyst:_quote_event",
        "src.ai.call_analyst:reconcile_conclusions",
        "a specific no-contact reason needs a real caller speech reference; its interpretation remains model-judged",
    ),
    ("CallConclusion", "agreed_terms"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "only caller-agreed values matching the independently committed fields can substantiate a completed action goal",
    ),
    ("CallConclusion", "caller_turn"): Reconciled(
        "src.ai.call_analyst:_quote_event",
        "src.ai.call_analyst:reconcile_conclusions",
        "a missing or non-caller source cannot supply the caller's words",
    ),
    ("CallConclusion", "answer_turn"): Reconciled(
        "src.ai.call_analyst:_quote_event",
        "src.ai.call_analyst:reconcile_conclusions",
        "a spoken answer must cite a later assistant or employee turn; a status reply supplies no booking evidence",
    ),
    ("CallConclusion", "collection_request_turn"): Reconciled(
        "src.ai.call_analyst:_quote_event",
        "src.ai.call_analyst:reconcile_conclusions",
        "collection progress requires a real earlier assistant or employee solicitation",
    ),
    ("CallConclusion", "caller_excerpt"): Reconciled(
        "src.ai.call_analyst:reconcile_conclusions",
        "src.ai.call_analyst:analyze_post_call",
        "question identity and collected data require a meaningful exact excerpt occurring once in the caller turn",
    ),
    ("SpokenFacts", "appointment"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "appointments require a supporting phrase from a public speech turn",
    ),
    ("AppointmentMention", "basis"): Reconciled(
        "src.ai.grounding:said_in_one_turn",
        "src.ai.call_analyst:reconcile_extracted_data",
        "the supporting words must occur together in a public speech turn",
    ),
    ("AppointmentMention", "time_words"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept in its spoken form only for a sourced appointment, from caller, assistant or employee speech",
    ),
    ("AppointmentMention", "service_words"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept in its spoken form only for a sourced appointment, from caller, assistant or employee speech",
    ),
    ("SpokenFacts", "email"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("SpokenFacts", "promised_payment_amount"): Reconciled(
        "src.ai.call_analyst:reconcile_extracted_data",
        "src.ai.call_analyst:analyze_post_call",
        "kept only when one turn actually contains it, in the caller's own words",
    ),
    ("FraudResult", "evidence_turn"): Reconciled(
        "src.ai.fraud_detection:grounded_quote",
        "src.ai.fraud_detection:classify_fraud",
        "only an existing assistant turn supplies the evidence quoted to ops",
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
}

UNRECONCILED = {}

UNRECONCILED_BASELINE = {("DedupVerdict", "duplicate_of")}

JUDGEMENTS = {
    ("ConversationTurn", "action"),
    ("ConversationTurn", "actions"),
    ("ConversationTurn", "intent"),
    ("ConversationTurn", "speech"),
    ("CallEnding", "question_pending"),
    ("CallEnding", "last_caller_move"),
    ("DedupVerdict", "reasoning"),
    ("DerivedSpecialty", "specialty"),
    ("TranscriptCallback", "asap"),
    ("TranscriptCallback", "request_state"),
    ("TranscriptCallback", "destination"),
    ("TranscriptCallback", "notes"),
    ("FraudResult", "risk_level"),
    ("FraudResult", "risk_score"),
    ("FraudResult", "rationale"),
    ("Guideline", "guideline"),
    ("Guideline", "reason"),
    ("CallConclusion", "kind"),
    ("CallConclusion", "request_summary"),
    ("CallConclusion", "answer_summary"),
    ("NoConnectionEvidence", "reason"),
    ("MoodPoint", "score"),
    ("PostCallAnalysis", "sentiment"),
    ("PostCallAnalysis", "sentiment_score"),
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
            if isinstance(output, ToolOutput):
                output = output.output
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
    missing = [name for name in SpokenFacts.model_fields if name not in INSTRUCTIONS]

    assert missing == []
