from dataclasses import dataclass
from typing import Protocol

from fastapi import Request, Response, WebSocket

from src.handlers.call_helpers.telephony.events import TelephonyEvent


class TelephonyProvider(Protocol):
    @property
    def stream_id(self) -> str | None: ...

    @property
    def frames_received(self) -> int: ...

    def parse_event(self, raw_message: str) -> TelephonyEvent | None: ...

    async def send_audio(self, ws: WebSocket, audio_b64: str) -> bool: ...

    async def send_mark(self, ws: WebSocket, name: str) -> bool: ...

    async def send_clear(self, ws: WebSocket) -> bool: ...

    async def send_reset_vad(self, ws: WebSocket) -> bool: ...

    async def send_dtmf(self, ws: WebSocket, digits: str) -> bool: ...


class TelephonyControlClient(Protocol):
    async def terminate_call(self, call_sid: str) -> bool: ...

    async def transfer_call(self, call_sid: str, to_number: str) -> bool: ...


@dataclass(frozen=True)
class InboundCallWebhook:
    called: str  # E.164 destination number (our DID being dialed)
    caller: str  # E.164 ANI (originating caller)
    session_id: str  # Provider-specific carrier session ID (LiveKit room name, …)


class TelephonyWebhookAdapter(Protocol):
    async def verify_signature(self, request: Request) -> bool: ...

    async def parse_inbound(self, request: Request) -> InboundCallWebhook: ...

    def build_success_response(self, call_id: str, ws_url: str, stream_token: str) -> Response: ...

    def build_rejection_response(self, error_code: str, message: str) -> Response: ...
