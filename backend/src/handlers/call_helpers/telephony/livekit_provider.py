import logging

import orjson
from fastapi import WebSocket

from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.telephony.events import (
    TelephonyCallerVadEvent,
    TelephonyDTMFReceived,
    TelephonyEvent,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyPlayoutEvent,
    TelephonyStreamStarted,
)

logger = logging.getLogger(__name__)

FRAME_INTERVAL_MS = 20


class LiveKitProvider:
    def __init__(self) -> None:
        self._stream_id: str | None = None
        self._frame_counter: int = 0

    @property
    def stream_id(self) -> str | None:
        return self._stream_id

    @property
    def frames_received(self) -> int:
        return self._frame_counter

    def parse_event(self, raw_message: str) -> TelephonyEvent | None:
        try:
            data = orjson.loads(raw_message)
        except orjson.JSONDecodeError, TypeError:
            return None

        event = data.get("event")
        if event is not None:
            return self._parse_event_envelope(event, data)

        media = data.get("media")
        if media and isinstance(media, dict) and "payload" in media:
            self._frame_counter += 1
            timestamp = media.get("timestamp", self._frame_counter * FRAME_INTERVAL_MS)
            return TelephonyMediaReceived(
                audio_payload=media["payload"],
                timestamp=int(timestamp),
                track=media.get("track", "caller"),
            )

        return None

    def _parse_event_envelope(self, event: str, data: dict) -> TelephonyEvent | None:
        match event:
            case "start":
                self._stream_id = data.get("stream_id", "")
                self._frame_counter = 0
                return TelephonyStreamStarted(
                    stream_id=self._stream_id,
                    voice_events=bool(data.get("voice_events")),
                    echo_free_input=bool(data.get("echo_free_input")),
                )
            case "mark":
                return TelephonyMarkReceived(name=data.get("name", ""))
            case "dtmf":
                return TelephonyDTMFReceived(digit=data.get("digit", ""))
            case "voice":
                started = bool(data.get("speaking"))
                return TelephonyCallerVadEvent(VadEvent.SPEECH_STARTED if started else VadEvent.SPEECH_ENDED)
            case "voice_pending":
                return TelephonyCallerVadEvent(VadEvent.SILENCE_STARTED)
            case "playout":
                return TelephonyPlayoutEvent(active=bool(data.get("active")))
            case _:
                return None

    async def send_audio(self, ws: WebSocket, audio_b64: str) -> bool:
        try:
            await ws.send_json({"event": "media", "media": {"payload": audio_b64}})
            return True
        except Exception:
            return False

    async def send_mark(self, ws: WebSocket, name: str) -> bool:
        try:
            await ws.send_json({"event": "mark", "mark": {"name": name}})
            return True
        except Exception:
            return False

    async def send_clear(self, ws: WebSocket) -> bool:
        try:
            await ws.send_json({"event": "clear"})
            return True
        except Exception:
            return False

    async def send_reset_vad(self, ws: WebSocket) -> bool:
        try:
            await ws.send_json({"event": "reset_vad"})
            return True
        except Exception:
            return False

    async def send_dtmf(self, ws: WebSocket, digits: str) -> bool:
        try:
            await ws.send_json({"event": "send_dtmf", "digits": digits})
            return True
        except Exception:
            return False
