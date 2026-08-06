from opentelemetry import metrics

from src.handlers.call_helpers.state import TurnLatency

_meter = metrics.get_meter("alloya.voice")
_turn_inference = _meter.create_histogram("voice.turn.inference", unit="ms", description="speech stopped → first audio")
_turn_eou_delay = _meter.create_histogram("voice.turn.eou_delay", unit="ms", description="caller stopped → VAD fired")
_turn_felt = _meter.create_histogram("voice.turn.felt", unit="ms", description="what the caller waits: eou + inference")


def record_turn(turn: TurnLatency) -> None:
    _turn_inference.record(turn.inference_ms)
    if turn.eou_delay_ms is not None:
        _turn_eou_delay.record(turn.eou_delay_ms)
    if turn.felt_ms is not None:
        _turn_felt.record(turn.felt_ms)
