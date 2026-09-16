import logging

from src.handlers.call_helpers.metrics import record_turn
from src.handlers.call_helpers.state import HeardSourceEnum, TurnLatencyTracker

logger = logging.getLogger(__name__)


class CallLatencyObserver:
    def __init__(self, tracker: TurnLatencyTracker, call_id: str = "") -> None:
        self._tracker = tracker
        self._call_id = call_id
        self._last_seen_item_id: str | None = None

    async def on_openai_event(self, event_type: str, data: dict, mono_now: float) -> None:
        if event_type == "input_audio_buffer.speech_stopped":
            self._tracker.mark_speech_stopped(mono_now)

        elif event_type in ("response.output_audio.delta", "response.audio.delta"):
            item_id = data.get("item_id")
            if item_id and item_id != self._last_seen_item_id:
                self._last_seen_item_id = item_id
                turn = self._tracker.mark_first_audio(mono_now, HeardSourceEnum.PROVIDER)
                if turn:
                    record_turn(turn)
                    logger.info(
                        f"Call {self._call_id} - Turn {turn.turn_index}: "
                        f"inference={turn.inference_ms}ms felt={turn.felt_ms}ms"
                    )
