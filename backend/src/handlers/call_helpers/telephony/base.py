from dataclasses import dataclass
from typing import Protocol

from fastapi import Request, Response, WebSocket

from src.handlers.call_helpers.telephony.events import TelephonyEvent


class TelephonyProvider(Protocol):
    @property
    def stream_id(self) -> str | None: ...

    def parse_event(self, raw_message: str) -> TelephonyEvent | None: ...

    async def send_audio(self, ws: WebSocket, audio_b64: str) -> bool: ...

    async def send_mark(self, ws: WebSocket, name: str) -> bool: ...

    async def send_clear(self, ws: WebSocket) -> bool: ...


class TelephonyControlClient(Protocol):
    async def terminate_call(self, call_sid: str) -> bool: ...

    async def transfer_call(self, call_sid: str, to_number: str) -> bool: ...

    async def send_dtmf(self, call_sid: str, digits: str) -> bool: ...

    async def send_sms(self, from_number: str, to_number: str, body: str) -> str | None: ...


@dataclass(frozen=True)
class InboundCallWebhook:
    called: str  # E.164 destination number (our DID being dialed)
    caller: str  # E.164 ANI (originating caller)
    session_id: str  # Provider-specific carrier session ID (Twilio CallSid, Voximplant call ID, …)


class TelephonyWebhookAdapter(Protocol):
    async def verify_signature(self, request: Request) -> bool: ...

    async def parse_inbound(self, request: Request) -> InboundCallWebhook: ...

    def build_success_response(self, *, call_id: str, ws_url: str, host: str) -> Response: ...

    def build_rejection_response(self, *, error_code: str, message: str) -> Response: ...

    def build_queued_response(self, *, workspace_id: str, host: str) -> Response: ...
