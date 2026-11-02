import hashlib
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from typing import Annotated
from uuid import UUID

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallStatusEnum,
    MessageKindEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SpeakerEnum,
)
from src.infrastructure.db import db_context
from src.infrastructure.storage import get_file_url
from src.infrastructure.tenancy import workspace_scope
from src.models.call import Call
from src.schemas.call import public_action_outcome
from src.schemas.dial import CALL_CONTEXT_MAX_CHARS, ClientReference
from src.schemas.mcp_telephony import (
    AssistantInfo,
    CallActionReceipt,
    CallCancelled,
    CallDetail,
    CallPlaced,
    CallSummary,
    PhoneNumberInfo,
    TranscriptTurn,
    UnavailableActionReceipt,
)
from src.security.auth import bearer_token, resolve_workspace_from_api_key
from src.security.destination_filter import allowed_country_codes_list
from src.services.assistant import AssistantService
from src.services.call import CallSearchTimeout, CallService
from src.services.dial import (
    AssistantNotFound,
    BillingNotAllowed,
    ClientReferenceConflict,
    DestinationBlocked,
    DoNotCall,
    NoPhoneNumber,
    ScheduledInPast,
    place_outbound_call,
)
from src.services.phone_number import PhoneNumberService
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

MIN_WRITE_ROLE = WorkspaceRoleEnum.MEMBER


@dataclass(frozen=True)
class McpPrincipal:
    workspace_id: UUID
    role: WorkspaceRoleEnum
    email_verified: bool


_principal_ctx: ContextVar[McpPrincipal | None] = ContextVar("mcp_principal", default=None)
_mcp_allowed_hosts = ["localhost", "127.0.0.1", "localhost:*", "127.0.0.1:*"]

MCP_DEDUP_WINDOW_SECONDS = 60
MCP_DEDUP_LOOKBACK_WINDOWS = 2
MCP_MAX_TRANSCRIPT_SELECTION = 50


if CONFIG.DOMAIN and CONFIG.DOMAIN not in _mcp_allowed_hosts:
    _mcp_allowed_hosts.append(CONFIG.DOMAIN)

telephony_mcp = MCPServer(
    "alloya",
    instructions=(
        "Telephony tools for an alloya workspace: place and cancel outbound calls, read call "
        "history and per-call details (typed action receipts, transcripts and recordings), search past conversations, "
        "and list the assistants and phone numbers available to run a call."
    ),
)


def _workspace_id() -> UUID:
    principal = _principal_ctx.get()
    if principal is None:
        raise PermissionError("not authenticated")
    return principal.workspace_id


def _assert_may_write() -> None:
    principal = _principal_ctx.get()
    if principal is None:
        raise PermissionError("not authenticated")
    if principal.role.rank < MIN_WRITE_ROLE.rank:
        raise PermissionError(
            f"This API key has {principal.role.value} access, which is read-only. "
            f"Placing calls needs {MIN_WRITE_ROLE.value} or higher."
        )


def _assert_may_spend() -> None:
    principal = _principal_ctx.get()
    if principal is None:
        raise PermissionError("not authenticated")
    if not principal.email_verified:
        raise PermissionError(
            "The account behind this API key has not confirmed its email address. "
            "Confirm it in the alloya dashboard to place calls."
        )


def workspace_tool(annotations: ToolAnnotations):

    def decorate(fn):
        @wraps(fn)
        async def guarded(*args, **kwargs):
            if not annotations.read_only_hint:
                _assert_may_write()
            try:
                return await fn(*args, **kwargs)
            except ValueError, PermissionError:
                raise
            except Exception:
                logger.exception(f"mcp_tool_failed: {fn.__name__}")
                raise ValueError("Internal error — please try again.") from None

        return telephony_mcp.tool(annotations=annotations)(guarded)

    return decorate


def _call_summary(call) -> CallSummary:
    return CallSummary(
        id=str(call.id),
        direction=call.direction,
        called_number=call.called_number,
        status=call.status,
        duration_seconds=call.duration or 0,
        created_at=call.created_at.isoformat(),
        summary=call.summary,
    )


def _transcript_turns(call: Call, sequences: list[int] | None) -> list[TranscriptTurn]:
    turns = []
    selected = set(sequences) if sequences is not None else None
    for m in sorted(call.messages, key=lambda m: m.sequence):
        if m.kind is not MessageKindEnum.SPEECH or (selected is not None and m.sequence not in selected):
            continue
        if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT, SpeakerEnum.OPERATOR):
            turns.append(
                TranscriptTurn(
                    speaker=m.speaker.value,
                    text=m.content,
                    sequence=m.sequence,
                    interrupted=m.interrupted,
                )
            )
    return turns


def _action_receipts(call: Call) -> tuple[list[CallActionReceipt], list[UnavailableActionReceipt]]:
    actions = []
    unavailable = []
    for m in sorted(call.messages, key=lambda m: m.sequence):
        if m.speaker is not SpeakerEnum.SYSTEM or m.kind is not MessageKindEnum.ACTION:
            continue
        receipt = public_action_outcome(m.action_outcome)
        if receipt is None:
            unavailable.append(UnavailableActionReceipt(sequence=m.sequence, created_at=m.created_at))
        else:
            actions.append(CallActionReceipt(sequence=m.sequence, created_at=m.created_at, **receipt.model_dump()))
    return actions, unavailable


def _presented_api_key(headers: dict[str, str]) -> str | None:
    return bearer_token(headers) or headers.get("x-api-key", "").strip() or None


async def _send_unauthorized(send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer realm="alloya"'),
            ],
        }
    )
    await send({"type": "http.response.body", "body": b'{"error":"missing or invalid bearer token"}'})


def _dedup_references(
    assistant_id: UUID,
    called_number: str,
    scheduled_at: datetime | None,
    context: str | None,
    phone_number_id: UUID | None,
) -> list[str]:
    base = f"mcp:{assistant_id}:{called_number}"
    if context:
        base += f":{hashlib.sha1(context.encode(), usedforsecurity=False).hexdigest()[:8]}"
    if phone_number_id is not None:
        base += f":{phone_number_id}"
    if scheduled_at is not None:
        return [f"{base}:{scheduled_at.isoformat()}"]
    bucket = int(utcnow().timestamp() // MCP_DEDUP_WINDOW_SECONDS)
    return [f"{base}:{bucket - back}" for back in range(MCP_DEDUP_LOOKBACK_WINDOWS)]


async def _recent_duplicate(db: AsyncSession, workspace_id: UUID, references: list[str]) -> Call | None:
    service = CallService(db)
    for reference in references:
        existing = await service.find_by_client_reference(workspace_id, reference)
        if existing is not None:
            return existing
    return None


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def get_call(
    call_id: Annotated[UUID, Field(description="The call UUID.")],
    include_transcript: Annotated[
        bool,
        Field(description="Also return the conversation turns."),
    ] = False,
    include_recording: Annotated[
        bool,
        Field(description="Also return a short-lived signed URL for the audio recording."),
    ] = False,
    transcript_sequences: Annotated[
        list[Annotated[int, Field(ge=0)]] | None,
        Field(
            min_length=1,
            max_length=MCP_MAX_TRANSCRIPT_SELECTION,
            description="Select up to 50 public speech positions instead of the full transcript. Automatically "
            "requests speech and restricts include_transcript too. Missing or non-speech positions are omitted.",
        ),
    ] = None,
) -> CallDetail | None:
    """Fetch one call's status, metadata, typed action receipts, extracted conversation details, summary, outcome, and sentiment; null if not found.
    Receipts describe recorded integration/MCP operations, not inferred booking success or caller authorization. Set
    include_transcript for all public speech, transcript_sequences for selected speech, or include_recording for a signed
    audio URL. Transport status, classified outcome and action receipts are distinct; none proves caller authorization.
    """
    async with db_context() as db:
        call = await CallService(db).get_call_evidence_for_workspace(
            call_id,
            _workspace_id(),
            include_transcript,
            transcript_sequences,
        )
        if not call:
            return None
        actions, unavailable_actions = _action_receipts(call)
        detail = CallDetail(
            id=str(call.id),
            direction=call.direction,
            called_number=call.called_number,
            status=call.status,
            duration_seconds=call.duration or 0,
            created_at=call.created_at.isoformat(),
            summary=call.summary,
            client_reference=call.client_reference,
            end_call_reason=call.end_call_reason,
            outcome=call.outcome,
            sentiment=call.sentiment,
            extracted_data=call.outcome_extracted_data,
            actions=actions,
            unavailable_actions=unavailable_actions,
            transcript=(
                _transcript_turns(call, transcript_sequences)
                if include_transcript or transcript_sequences is not None
                else None
            ),
        )
        recording_key = call.recording_key if include_recording else None
    if recording_key:
        detail.recording_url = await get_file_url(recording_key)
    return detail


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=True,
    )
)
async def make_call(
    called_number: Annotated[
        str,
        Field(
            description=(
                "Number to dial, E.164 (e.g. +70001234567). RU (+7) and BY (+375) only; premium ranges blocked."
            )
        ),
    ],
    assistant_id: Annotated[
        UUID,
        Field(description="UUID of the assistant that will conduct the call — use list_assistants to find IDs."),
    ],
    scheduled_at: Annotated[
        AwareDatetime | None,
        Field(
            description="Optional ISO-8601 time WITH a timezone offset (e.g. 2026-06-20T10:00:00Z) to place the "
            "call later. Omit to call now."
        ),
    ] = None,
    phone_number_id: Annotated[
        UUID | None,
        Field(
            description="Which of the workspace's numbers to call FROM — use list_phone_numbers to find IDs. "
            "Omit for the workspace default."
        ),
    ] = None,
    context: Annotated[
        str | None,
        Field(
            max_length=CALL_CONTEXT_MAX_CHARS,
            description=(
                "Optional briefing for THIS call: why the assistant is calling and what it should know or "
                "communicate (e.g. 'Заказ №123 готов, доставка в пятницу — сообщить клиенту'). The assistant "
                "weaves it into the conversation in its own words; it supplements, not replaces, the "
                "assistant's standing instructions."
            ),
        ),
    ] = None,
    client_reference: Annotated[
        ClientReference | None,
        Field(
            description="Your durable workspace-scoped retry identity, shared with REST dialing. Reuse the same "
            "value and call parameters after minutes or hours; changed parameters conflict. Retained only while "
            "the call exists. Omit for short-window deduplication, not durable retry protection. Identity does not "
            "authorize a call or certify its outcome.",
        ),
    ] = None,
) -> CallPlaced:
    """Place an outbound call: an alloya assistant dials the number and speaks with whoever answers. Pass
    context to brief the assistant on this call's purpose and client_reference for durable retries. Runs asynchronously;
    poll get_call for status and recorded outcomes. A replay returns the original call, never resumes a terminal call.
    """
    _assert_may_spend()
    workspace_id = _workspace_id()
    context = context.strip() or None if context else None
    references = (
        [client_reference]
        if client_reference is not None
        else _dedup_references(assistant_id, called_number, scheduled_at, context, phone_number_id)
    )
    async with db_context() as db:
        replay = await _recent_duplicate(db, workspace_id, references)
        reference = replay.client_reference if replay is not None else references[0]
        try:
            call = await place_outbound_call(
                db,
                workspace_id,
                called_number,
                assistant_id,
                scheduled_at=scheduled_at,
                phone_number_id=phone_number_id,
                client_reference=reference,
                context=context,
            )
        except DestinationBlocked as e:
            if e.reason == "country":
                raise ValueError(
                    f"Calls are only allowed to numbers with country code {allowed_country_codes_list()}."
                ) from e
            raise ValueError("Calls to this number are not supported.") from e
        except DoNotCall as e:
            raise ValueError(
                f"{called_number} asked not to be called and is on this workspace's do-not-call list — "
                "do not retry; only the workspace can remove it."
            ) from e
        except AssistantNotFound as e:
            raise ValueError(f"Assistant {assistant_id} not found in this workspace.") from e
        except BillingNotAllowed as e:
            logger.info(f"mcp_make_call_billing_blocked: workspace={workspace_id}: {e.reason}")
            raise ValueError(
                "This workspace cannot place calls right now — check its plan and balance in the alloya dashboard."
            ) from e
        except NoPhoneNumber as e:
            if phone_number_id is not None:
                raise ValueError(
                    f"phone_number_id {phone_number_id} did not match a number that can place calls — "
                    "see list_phone_numbers."
                ) from e
            raise ValueError("No connected phone number in this workspace — add one first.") from e
        except ScheduledInPast as e:
            raise ValueError("scheduled_at must be a future time.") from e
        except ClientReferenceConflict as e:
            raise ValueError(
                f"A different call is already registered under this request ({e.existing_call_id})."
            ) from e

    return CallPlaced(
        call_id=str(call.id),
        client_reference=reference,
        status=call.status,
        message=(
            f"Call already registered — reusing it ({call.status.value})."
            if replay is not None
            else f"Call registered ({call.status.value})."
        ),
    )


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def cancel_call(
    call_id: Annotated[UUID, Field(description="UUID of the call to cancel — from make_call or list_calls.")],
) -> CallCancelled:
    """Cancel a scheduled or queued call before it dials. Cancelling an already-cancelled call succeeds
    (safe to retry); a call that is already running or finished cannot be cancelled.
    """
    async with db_context() as db:
        service = CallService(db)
        call = await service.get_call_for_workspace(call_id, _workspace_id())
        if not call:
            raise ValueError(f"Call {call_id} not found in this workspace.")
        if call.status == CallStatusEnum.CANCELLED:
            return CallCancelled(call_id=str(call.id), status=call.status.value, message="Call was already cancelled.")
        if call.status not in (CallStatusEnum.SCHEDULED, CallStatusEnum.QUEUED):
            raise ValueError(f"Call is {call.status.value} — only scheduled or queued calls can be cancelled.")
        call = await service.cancel_call(call)
        if call.status is not CallStatusEnum.CANCELLED:
            raise ValueError(f"Call is {call.status.value} — cancellation did not stop dialing.")
    return CallCancelled(call_id=str(call.id), status=call.status.value, message="Call cancelled — it will not dial.")


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def list_calls(
    limit: Annotated[int, Field(ge=1, le=100, description="Max calls to return (1-100).")] = 10,
    status: Annotated[CallStatusEnum | None, Field(description="Filter by call status. Omit for all.")] = None,
    direction: Annotated[CallDirectionEnum | None, Field(description="Filter by call direction. Omit for all.")] = None,
    since: Annotated[
        AwareDatetime | None,
        Field(description="Only calls created at or after this ISO-8601 time WITH a timezone offset. Omit for all."),
    ] = None,
) -> list[CallSummary]:
    """List the workspace's most recent calls, newest first. Call get_call with include_transcript /
    include_recording for a single call's full details.
    """
    async with db_context() as db:
        calls, _ = await CallService(db).list_calls_for_workspace(
            _workspace_id(),
            page=1,
            page_size=limit,
            status=status,
            direction=direction,
            created_after=since,
        )
        return [_call_summary(call) for call in calls]


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def search_calls(
    query: Annotated[
        str,
        Field(
            min_length=2,
            max_length=100,
            description="Words to find in transcripts and summaries, Russian morphology-aware "
            "(e.g. 'жаловался на доставку').",
        ),
    ],
    limit: Annotated[int, Field(ge=1, le=50, description="Max calls to return (1-50).")] = 10,
) -> list[CallSummary]:
    """Full-text search over the workspace's call transcripts and summaries, most relevant first.
    Use get_call with include_transcript for the matching conversation.
    """
    async with db_context() as db:
        try:
            calls, _ = await CallService(db).list_calls_for_workspace(
                _workspace_id(), page=1, page_size=limit, search=query
            )
        except CallSearchTimeout as e:
            raise ValueError("Search took too long — try fewer or more specific words.") from e
        return [_call_summary(call) for call in calls]


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    )
)
async def list_phone_numbers(
    limit: Annotated[int, Field(ge=1, le=100, description="Max numbers to return (1-100).")] = 20,
) -> list[PhoneNumberInfo]:
    """List the workspace's connected phone numbers. Numbers with can_place_calls=true can be passed to
    make_call as phone_number_id to choose the caller ID."""
    async with db_context() as db:
        numbers, _ = await PhoneNumberService(db).list_phone_numbers(_workspace_id(), page=1, page_size=limit)
        return [
            PhoneNumberInfo(
                id=str(n.id),
                phone_number=n.phone_number,
                friendly_name=n.friendly_name,
                status=n.status,
                can_place_calls=(
                    n.status == PhoneNumberStatusEnum.ACTIVE and n.source != PhoneNumberSourceEnum.BYOC_FORWARDING
                ),
            )
            for n in numbers
        ]


@workspace_tool(
    annotations=ToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def list_assistants(
    limit: Annotated[int, Field(ge=1, le=100, description="Max assistants to return (1-100).")] = 10,
) -> list[AssistantInfo]:
    """List the workspace's assistants. Pass an assistant's id to make_call."""
    async with db_context() as db:
        assistants, _ = await AssistantService(db).list_assistants(_workspace_id(), page=1, page_size=limit)
        return [
            AssistantInfo(id=str(a.id), name=a.name, description=a.description, role=a.role_type) for a in assistants
        ]


def build_mcp_app():
    inner = telephony_mcp.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_mcp_allowed_hosts,
        ),
    )

    async def app(scope, receive, send):
        if scope["type"] != "http":
            await inner(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        resolved = await resolve_workspace_from_api_key(_presented_api_key(headers))
        if resolved is None:
            await _send_unauthorized(send)
            return

        token = _principal_ctx.set(
            McpPrincipal(
                workspace_id=resolved.workspace_id,
                role=resolved.role,
                email_verified=resolved.email_verified,
            )
        )
        try:
            async with workspace_scope(resolved.workspace_id):
                await inner(scope, receive, send)
        finally:
            _principal_ctx.reset(token)

    return app
