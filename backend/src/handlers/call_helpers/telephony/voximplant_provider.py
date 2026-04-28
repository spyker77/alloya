import logging

import orjson
from fastapi import WebSocket

from src.handlers.call_helpers.telephony.events import (
    TelephonyDTMFReceived,
    TelephonyEvent,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyStreamStarted,
    TelephonyStreamStopped,
)

logger = logging.getLogger(__name__)


class VoximplantProvider:
    """Voximplant VoxEngine WebSocket adapter.

    The VoxEngine scenario opens a WebSocket to our server and streams base64-encoded
    audio (ULAW 8 kHz by default) in JSON envelopes. Lifecycle events (start / stop /
    dtmf / mark) are sent as custom JSON messages alongside the sendMediaTo audio frames.
    """

    # Voximplant media frames don't carry timestamps (unlike Twilio); we synthesise them.
    _FRAME_INTERVAL_MS = 20  # Voximplant recommended chunk duration

    def __init__(self) -> None:
        self._stream_id: str | None = None
        self._frame_counter: int = 0

    @property
    def stream_id(self) -> str | None:
        return self._stream_id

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
            timestamp = media.get("timestamp", self._frame_counter * self._FRAME_INTERVAL_MS)
            return TelephonyMediaReceived(
                audio_payload=media["payload"],
                timestamp=int(timestamp),
            )

        return None

    def _parse_event_envelope(self, event: str, data: dict) -> TelephonyEvent | None:
        match event:
            case "start":
                self._stream_id = data.get("stream_id", "")
                self._frame_counter = 0
                return TelephonyStreamStarted(stream_id=self._stream_id)
            case "stop":
                return TelephonyStreamStopped()
            case "mark":
                return TelephonyMarkReceived(name=data.get("name", ""))
            case "dtmf":
                return TelephonyDTMFReceived(digit=data.get("digit", ""))
            case _:
                logger.debug("Unknown Voximplant event type: %s", event)
                return None

    async def send_audio(self, ws: WebSocket, audio_b64: str) -> bool:
        # VoxEngine receives this via webSocket.onmessage and plays it via webSocket.sendMediaTo(call).
        try:
            await ws.send_json(
                {
                    "event": "media",
                    "media": {"payload": audio_b64},
                }
            )
            return True
        except Exception:
            return False

    async def send_mark(self, ws: WebSocket, name: str) -> bool:
        try:
            await ws.send_json(
                {
                    "event": "mark",
                    "mark": {"name": name},
                }
            )
            return True
        except Exception:
            return False

    async def send_clear(self, ws: WebSocket) -> bool:
        try:
            await ws.send_json(
                {
                    "event": "clear",
                }
            )
            return True
        except Exception:
            return False
