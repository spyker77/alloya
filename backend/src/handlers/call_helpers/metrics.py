from opentelemetry import metrics

from src.handlers.call_helpers.state import TurnLatency

_meter = metrics.get_meter("alloya.voice")
_turn_inference = _meter.create_histogram("voice.turn.inference", unit="ms", description="speech stopped → first audio")


def record_turn(turn: TurnLatency) -> None:
    _turn_inference.record(turn.inference_ms)
