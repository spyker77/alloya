from opentelemetry import metrics

from src.ai.eou.detector import EndOfUtterance
from src.handlers.call_helpers.caller_turn_engine import CallerResumedAfterCommit, CommitCallerTurn
from src.handlers.call_helpers.state import TurnLatency

_meter = metrics.get_meter("alloya.voice")
_turn_inference = _meter.create_histogram(
    "voice.turn.inference",
    unit="ms",
    description="speech stopped → first audio",
)
_turn_felt = _meter.create_histogram(
    "voice.turn.felt",
    unit="ms",
    description="what the caller waits: VAD silence window + inference",
)
_turn_first_audio = _meter.create_histogram(
    "voice.turn.first_audio",
    unit="ms",
    description="speech stopped → the first audio the caller heard, by source",
)
_caller_turn = _meter.create_counter(
    "voice.caller.turn",
    description="caller turns we closed, by what closed them",
)
_caller_rescores = _meter.create_histogram(
    "voice.caller.rescores",
    description="how many times a turn was re-scored before it closed",
)
_caller_resumed = _meter.create_counter(
    "voice.caller.resumed_after_commit",
    description="caller was still talking after we closed their turn, by what closed it",
)
_caller_resumed_after = _meter.create_histogram(
    "voice.caller.resumed_after",
    unit="ms",
    description="how soon the caller resumed after we closed their turn",
)
_eou_probability = _meter.create_histogram(
    "voice.eou.probability",
    description="end-of-utterance model score at every endpoint decision",
)


def record_turn(turn: TurnLatency) -> None:
    if turn.inference_ms is None or turn.felt_ms is None:
        return
    answer = {"source": str(turn.answer_source)}
    _turn_inference.record(turn.inference_ms, answer)
    _turn_felt.record(turn.felt_ms, answer)
    _turn_first_audio.record(turn.first_audio_ms, {"source": str(turn.first_audio_source)})


def record_caller_turn(commit: CommitCallerTurn) -> None:
    rung = "cap" if commit.reason.value == "cap" else str(commit.rescores)
    attributes = {"reason": commit.reason.value, "rung": rung}
    _caller_turn.add(1, attributes)
    _caller_rescores.record(commit.rescores, attributes)


def record_caller_resumed(resumed: CallerResumedAfterCommit) -> None:
    rung = "cap" if resumed.rung is None else str(resumed.rung)
    attributes = {"reason": resumed.reason.value, "rung": rung}
    _caller_resumed.add(1, attributes)
    _caller_resumed_after.record(resumed.after_ms, attributes)


def record_endpoint_score(decision: EndOfUtterance, rung: int, threshold: float) -> None:
    _eou_probability.record(decision.probability, {"rung": str(rung), "threshold": threshold})
