from opentelemetry import metrics

from src.handlers.call_helpers.state import TurnLatency

_meter = metrics.get_meter("alloya.voice")
_turn_pipeline = _meter.create_histogram("voice.turn.pipeline", unit="ms", description="last media → first audio")
_turn_inference = _meter.create_histogram("voice.turn.inference", unit="ms", description="speech stopped → first audio")
_turn_vad = _meter.create_histogram("voice.turn.vad", unit="ms", description="last media → speech stopped")


def record_turn(turn: TurnLatency) -> None:
    _turn_pipeline.record(turn.pipeline_ms)
    _turn_inference.record(turn.inference_ms)
    _turn_vad.record(turn.vad_ms)
