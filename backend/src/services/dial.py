import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.models.call import Call
from src.security.destination_filter import looks_like_bad_destination
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.taskiq.tasks.call import process_call_task
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class DialError(Exception):
    """Base for outbound-call placement failures."""


class DestinationBlocked(DialError):
    def __init__(self, reason: str) -> None:  # reason: "country" | "premium"
        self.reason = reason
        super().__init__(reason)


class AssistantNotFound(DialError):
    pass


class BillingNotAllowed(DialError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NoPhoneNumber(DialError):
    pass


class ScheduledInPast(DialError):
    pass


async def place_outbound_call(
    db: AsyncSession,
    workspace_id: UUID,
    called_number: str,
    assistant_id: UUID,
    scheduled_at: datetime | None = None,
) -> Call:
    if reason := looks_like_bad_destination(called_number):
        raise DestinationBlocked(reason)

    if scheduled_at is not None and scheduled_at <= utcnow():
        raise ScheduledInPast()

    call_service = CallService(db)
    assistant_config = await call_service.load_assistant_config(assistant_id, workspace_id)
    if not assistant_config:
        raise AssistantNotFound(str(assistant_id))

    allowed, billing_reason = await can_workspace_make_calls(workspace_id)
    if not allowed:
        raise BillingNotAllowed(billing_reason)

    phone, _ = await call_service.phone_service.get_available_phone_for_workspace(workspace_id)
    if not phone:
        raise NoPhoneNumber()

    call = await call_service.create_outbound_call(
        called_number=called_number,
        outgoing_number=phone.phone_number,
        assistant_id=assistant_id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
        scheduled_at=scheduled_at,
    )
    if scheduled_at is None:
        await process_call_task.kiq(str(call.id))
        logger.info(f"Queued outbound call {call.id} for workspace {workspace_id}")
    else:
        logger.info(f"Scheduled outbound call {call.id} for {scheduled_at} (workspace {workspace_id})")
    return call
