import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE
from src.enums.telephony import CallStatusEnum
from src.models.call import Call
from src.schemas.dial import DialRequestIdentity, validate_client_reference
from src.security.destination_filter import looks_like_bad_destination
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.dial_errors import AssistantNotFound as AssistantNotFound
from src.services.dial_errors import BillingNotAllowed as BillingNotAllowed
from src.services.dial_errors import ClientReferenceConflict as ClientReferenceConflict
from src.services.dial_errors import DestinationBlocked as DestinationBlocked
from src.services.dial_errors import DialError as DialError
from src.services.dial_errors import DoNotCall as DoNotCall
from src.services.dial_errors import NoPhoneNumber as NoPhoneNumber
from src.services.dial_errors import ScheduledInPast as ScheduledInPast
from src.services.do_not_call import is_do_not_call
from src.taskiq.tasks.call import process_call_task
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


def _matching_replay(
    existing: Call,
    called_number: str,
    assistant_id: UUID,
    scheduled_at: datetime | None,
    phone_number_id: UUID | None,
    context: str | None,
) -> Call:
    identity = (
        DialRequestIdentity.model_validate(existing.dial_request)
        if existing.dial_request is not None
        else DialRequestIdentity(
            called_number=existing.called_number,
            assistant_id=existing.assistant_id,
            phone_number_id=existing.phone_number_id,
            scheduled_at=existing.scheduled_at,
            context=(existing.call_variables or {}).get(CALL_CONTEXT_VARIABLE),
        )
    )
    if (
        identity.called_number != normalize_to_e164(called_number)
        or identity.assistant_id != assistant_id
        or identity.scheduled_at != scheduled_at
        or (phone_number_id is not None and identity.phone_number_id != phone_number_id)
        or identity.context != context
    ):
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
        validate_client_reference(client_reference)
        existing = await CallService(db).find_by_client_reference(workspace_id, client_reference)
        if existing is not None:
            logger.info(f"Replaying call {existing.id} for client_reference {client_reference!r}")
            return _matching_replay(existing, called_number, assistant_id, scheduled_at, phone_number_id, context)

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

    admission = await call_service.create_outbound_call(
        called_number=called_number,
        outgoing_number=phone.phone_number,
        assistant_id=assistant_id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
        scheduled_at=scheduled_at,
        client_reference=client_reference,
        call_variables={CALL_CONTEXT_VARIABLE: context} if context else None,
    )
    call = admission.call
    if not admission.created:
        return _matching_replay(call, called_number, assistant_id, scheduled_at, phone_number_id, context)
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
        discarded = await db.scalar(
            delete(Call)
            .where(
                Call.id == call.id,
                Call.status == CallStatusEnum.QUEUED,
                Call.dial_claimed_at.is_(None),
                Call.call_sid.is_(None),
                Call.started_at.is_(None),
            )
            .returning(Call.id)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        if discarded is not None:
            logger.exception(f"Enqueue failed for call {discarded}")
            raise
        await db.refresh(call)
        logger.warning(f"Broker acknowledgement lost after worker admission for call {call.id}", exc_info=True)


async def enqueue_paced_call(call_id: UUID) -> bool:
    try:
        await process_call_task.kiq(str(call_id))
        return True
    except Exception:
        logger.exception(f"Failed to queue paced call {call_id}; left for the reaper")
        return False
