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


class TwilioProvider:
    """Twilio Media Streams adapter — JSON envelopes over WebSocket with base64 µ-law 8kHz audio."""

    def __init__(self) -> None:
        self._stream_sid: str | None = None

    @property
    def stream_id(self) -> str | None:
        return self._stream_sid

    def parse_event(self, raw_message: str) -> TelephonyEvent | None:
        try:
            data = orjson.loads(raw_message)
        except orjson.JSONDecodeError, TypeError:
            return None

        event = data.get("event")

        match event:
            case "start":
                self._stream_sid = data["start"]["streamSid"]
                return TelephonyStreamStarted(stream_id=self._stream_sid)
            case "media":
                return TelephonyMediaReceived(
                    audio_payload=data["media"]["payload"],
                    timestamp=int(data["media"]["timestamp"]),
                )
            case "stop":
                return TelephonyStreamStopped()
            case "mark":
                return TelephonyMarkReceived(name=data.get("mark", {}).get("name", ""))
            case "dtmf":
                return TelephonyDTMFReceived(digit=data.get("dtmf", {}).get("digit", ""))
            case _:
                return None

    async def send_audio(self, ws: WebSocket, audio_b64: str) -> bool:
        try:
            await ws.send_json(
                {
                    "event": "media",
                    "streamSid": self._stream_sid,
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
                    "streamSid": self._stream_sid,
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
                    "streamSid": self._stream_sid,
                }
            )
            return True
        except Exception:
            return False
