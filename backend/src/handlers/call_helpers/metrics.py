from opentelemetry import metrics

from src.ai.eou.detector import EndOfUtterance
from src.handlers.call_helpers.caller_turn_engine import CallerResumedAfterCommit, CommitCallerTurn
from src.handlers.call_helpers.state import TurnLatency

_meter = metrics.get_meter("alloya.voice")
_turn_inference = _meter.create_histogram("voice.turn.inference", unit="ms", description="speech stopped → first audio")
_turn_felt = _meter.create_histogram(
    "voice.turn.felt", unit="ms", description="what the caller waits: VAD silence window + inference"
)
_caller_turn = _meter.create_counter("voice.caller.turn", description="caller turns we closed, by what closed them")
_caller_rescores = _meter.create_histogram(
    "voice.caller.rescores", description="how many times a turn was re-scored before it closed"
)
_caller_resumed = _meter.create_counter(
    "voice.caller.resumed_after_commit",
    description="caller was still talking after we closed their turn, by what closed it",
)
_caller_resumed_after = _meter.create_histogram(
    "voice.caller.resumed_after", unit="ms", description="how soon the caller resumed after we closed their turn"
)
_eou_probability = _meter.create_histogram(
    "voice.eou.probability", description="end-of-utterance model score at every endpoint decision"
)


def record_turn(turn: TurnLatency) -> None:
    _turn_inference.record(turn.inference_ms)
    _turn_felt.record(turn.felt_ms)


def record_caller_turn(commit: CommitCallerTurn) -> None:
    _caller_turn.add(1, {"reason": commit.reason.value})
    _caller_rescores.record(commit.rescores)


def record_caller_resumed(resumed: CallerResumedAfterCommit) -> None:
    _caller_resumed.add(1, {"reason": resumed.reason.value})
    _caller_resumed_after.record(resumed.after_ms)


def record_endpoint_score(decision: EndOfUtterance) -> None:
    if decision.inferred:
        _eou_probability.record(decision.probability)
