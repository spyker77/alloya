from dataclasses import dataclass
from typing import Protocol

from fastapi import Request, Response, WebSocket

from src.handlers.call_helpers.telephony.events import TelephonyEvent


class TelephonyProvider(Protocol):
    """Wire-protocol adapter for telephony WebSocket connections.

    Translates between provider-specific wire formats (Twilio JSON, Voximplant binary, etc.)
    and normalized TelephonyEvent objects.
    """

    @property
    def stream_id(self) -> str | None: ...

    def parse_event(self, raw_message: str) -> TelephonyEvent | None: ...

    async def send_audio(self, ws: WebSocket, audio_b64: str) -> bool: ...

    async def send_mark(self, ws: WebSocket, name: str) -> bool: ...

    async def send_clear(self, ws: WebSocket) -> bool: ...


class TelephonyControlClient(Protocol):
    """Out-of-band call control operations (REST API calls, not WebSocket)."""

    async def terminate_call(self, call_sid: str) -> bool: ...

    async def transfer_call(self, call_sid: str, to_number: str) -> bool: ...

    async def send_dtmf(self, call_sid: str, digits: str) -> bool: ...

    async def send_sms(self, from_number: str, to_number: str, body: str) -> str | None:
        """Returns message SID on success, None on failure."""
        ...


@dataclass(frozen=True)
class InboundCallWebhook:
    """Normalized shape parsed out of a provider-specific inbound webhook.

    Every provider's inbound payload boils down to "someone is calling this
    DID from that ANI, here's the carrier session ID for correlation". The
    adapter's job is to pull these fields out of whatever envelope the
    provider uses (Twilio Form, Voximplant JSON, future Telnyx YAML or
    whatever) so the downstream service layer doesn't grow N branches.
    """

    called: str  # E.164 destination number (our DID being dialed)
    caller: str  # E.164 ANI (originating caller)
    session_id: str  # Provider-specific carrier session ID (Twilio CallSid, Voximplant call ID, …)


class TelephonyWebhookAdapter(Protocol):
    """Adapter for provider-specific inbound HTTP webhooks.

    Mirrors ``TelephonyProvider`` (which handles the WebSocket media leg) but
    on the HTTP side. Each provider drops in an implementation; the route
    handler in ``api/webhooks.py`` dispatches via the factory and stays
    agnostic of which provider is wired up.

    Three responsibilities, in the order the request flows:

      1. ``verify_signature``   — fail-fast auth before parsing.
      2. ``parse_inbound``      — pull ``InboundCallWebhook`` out of the body.
      3. ``build_response``     — turn the service-layer outcome into a
                                  provider-shaped HTTP response (TwiML for
                                  Twilio, JSON for Voximplant, …).

    Keeping these as separate steps means signature verification can run
    as a FastAPI dependency (denying invalid requests before they touch
    the DB), and the response builder can be unit-tested without an HTTP
    fixture.
    """

    async def verify_signature(self, request: Request) -> bool:
        """Return ``True`` if the request HMAC matches the configured secret.

        Implementations MUST read the request body in a way that doesn't
        consume it for downstream parsing (use ``await request.body()`` —
        Starlette caches it). If no secret is configured (e.g. dev), the
        adapter is free to return ``True`` and emit a warning, but
        production deployments SHOULD configure secrets in CI.
        """
        ...

    async def parse_inbound(self, request: Request) -> InboundCallWebhook:
        """Parse provider-specific request body into the normalized shape.

        Raises ``HTTPException(400)`` with an RFC 9457 problem detail body
        if the request shape is malformed.
        """
        ...

    def build_success_response(self, *, call_id: str, ws_url: str, host: str) -> Response:
        """Build the HTTP response that tells the provider where to stream
        media for an accepted call (TwiML ``<Stream>`` for Twilio, JSON
        ``{call_id, ws_url}`` for Voximplant).
        """
        ...

    def build_rejection_response(self, *, error_code: str, message: str) -> Response:
        """Build the HTTP response when ``process_inbound_call`` declines
        the call (unknown number, inactive, no assistant, etc.). Twilio
        returns TwiML ``<Say>...</Say><Hangup/>``; Voximplant returns
        ``application/problem+json`` per RFC 9457.
        """
        ...

    def build_queued_response(self, *, workspace_id: str, host: str) -> Response:
        """Build the response when capacity is saturated and the call should
        wait in the workspace's queue. Twilio uses TwiML ``<Enqueue>`` here;
        Voximplant providers may not support the queue concept yet, in
        which case they fall back to ``build_rejection_response``.
        """
        ...
