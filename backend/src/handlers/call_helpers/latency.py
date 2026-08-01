import logging

from src.handlers.call_helpers.audio_clock import AudioClock
from src.handlers.call_helpers.metrics import record_turn
from src.handlers.call_helpers.state import TurnLatencyTracker

logger = logging.getLogger(__name__)


class CallLatencyObserver:
    def __init__(self, tracker: TurnLatencyTracker, audio_clock: AudioClock, call_id: str = "") -> None:
        self._tracker = tracker
        self._clock = audio_clock
        self._call_id = call_id
        self._last_seen_item_id: str | None = None

    async def on_openai_event(self, event_type: str, data: dict, mono_now: float) -> None:
        if event_type == "input_audio_buffer.speech_stopped":
            end_ms = data.get("audio_end_ms")
            self._tracker.mark_speech_stopped(mono_now, self._clock.at(end_ms) if end_ms is not None else None)
            self._clock.on_commit()

        elif event_type in ("response.output_audio.delta", "response.audio.delta"):
            item_id = data.get("item_id")
            if item_id and item_id != self._last_seen_item_id:
                self._last_seen_item_id = item_id
                turn = self._tracker.mark_first_audio_delta(mono_now)
                if turn:
                    record_turn(turn)
                    eou = "n/a" if turn.eou_delay_ms is None else f"{turn.eou_delay_ms}ms"
                    logger.info(
                        f"Call {self._call_id} - Turn {turn.turn_index}: "
                        f"inference={turn.inference_ms}ms eou_delay={eou}"
                    )
