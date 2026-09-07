import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE
from src.models.call import Call
from src.security.destination_filter import looks_like_bad_destination
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.do_not_call import DO_NOT_CALL_DETAIL, is_do_not_call
from src.taskiq.tasks.call import process_call_task
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class DialError(Exception):
    pass


class DestinationBlocked(DialError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class AssistantNotFound(DialError):
    pass


class DoNotCall(DialError):
    def __init__(self) -> None:
        super().__init__(DO_NOT_CALL_DETAIL)


class BillingNotAllowed(DialError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NoPhoneNumber(DialError):
    pass


class ScheduledInPast(DialError):
    pass


class ClientReferenceConflict(DialError):
    def __init__(self, existing_call_id: UUID):
        self.existing_call_id = existing_call_id


def _matching_replay(existing: Call, called_number: str, assistant_id: UUID) -> Call:
    if existing.called_number != normalize_to_e164(called_number) or existing.assistant_id != assistant_id:
        raise ClientReferenceConflict(existing.id)
    return existing


async def place_outbound_call(
    db: AsyncSession,
    workspace_id: UUID,
    called_number: str,
    assistant_id: UUID,
    scheduled_at: datetime | None = None,
    phone_number_id: UUID | None = None,
    client_reference: str | None = None,
    context: str | None = None,
) -> Call:
    context = context.strip() or None if context else None
    if client_reference is not None:
        existing = await CallService(db).find_by_client_reference(workspace_id, client_reference)
        if existing is not None:
            logger.info(f"Replaying call {existing.id} for client_reference {client_reference!r}")
            return _matching_replay(existing, called_number, assistant_id)

    if reason := looks_like_bad_destination(called_number):
        raise DestinationBlocked(reason)
    if await is_do_not_call(db, workspace_id, called_number):
        raise DoNotCall()

    if scheduled_at is not None and scheduled_at <= utcnow():
        raise ScheduledInPast()

    call_service = CallService(db)
    assistant_config = await call_service.load_assistant_config(assistant_id, workspace_id)
    if not assistant_config:
        raise AssistantNotFound(str(assistant_id))

    allowed, billing_reason = await can_workspace_make_calls(db, workspace_id)
    if not allowed:
        raise BillingNotAllowed(billing_reason)

    phone, _ = await call_service.phone_service.get_available_phone_for_workspace(workspace_id, phone_number_id)
    if not phone:
        raise NoPhoneNumber()

    try:
        call = await call_service.create_outbound_call(
            called_number=called_number,
            outgoing_number=phone.phone_number,
            assistant_id=assistant_id,
            assistant_config=assistant_config,
            phone_number_id=phone.id,
            scheduled_at=scheduled_at,
            client_reference=client_reference,
            call_variables={CALL_CONTEXT_VARIABLE: context} if context else None,
        )
    except IntegrityError:
        await db.rollback()
        existing = (
            await call_service.find_by_client_reference(workspace_id, client_reference)
            if client_reference is not None
            else None
        )
        if existing is None:
            raise
        logger.info(f"Dial race for client_reference {client_reference!r}; replaying call {existing.id}")
        return _matching_replay(existing, called_number, assistant_id)
    if scheduled_at is None:
        await enqueue_call_or_discard(db, call)
        logger.info(f"Queued outbound call {call.id} for workspace {workspace_id}")
    else:
        logger.info(f"Scheduled outbound call {call.id} for {scheduled_at} (workspace {workspace_id})")
    return call


async def enqueue_call_or_discard(db: AsyncSession, call: Call) -> None:
    try:
        await process_call_task.kiq(str(call.id))
    except Exception:
        await db.delete(call)
        await db.commit()
        logger.exception(f"Enqueue failed for call {call.id}; discarded so a retry can dial")
        raise


async def enqueue_paced_call(call_id: UUID) -> bool:
    try:
        await process_call_task.kiq(str(call_id))
        return True
    except Exception:
        logger.exception(f"Failed to queue paced call {call_id}; left for the reaper")
        return False
