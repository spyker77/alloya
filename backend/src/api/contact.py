import logging

from fastapi import APIRouter

from src.schemas.contact import ContactMessageCreate, ContactMessageResponse
from src.security.bot_traps import looks_like_bot
from src.taskiq.tasks.email import send_contact_form_notification_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/contact", tags=["contact"])


@router.post("")
async def submit_contact_form(payload: ContactMessageCreate) -> ContactMessageResponse:
    """Публичная контактная форма сайта."""
    if reason := looks_like_bot(payload):
        # Silent 200 — never give bots a learning signal.
        logger.warning(f"contact_form_dropped reason={reason}")
        return ContactMessageResponse()

    await send_contact_form_notification_task.kiq(
        sender_name=payload.name.strip(),
        sender_email=str(payload.email),
        message=payload.message.strip(),
    )
    logger.info("Contact form submission queued")

    return ContactMessageResponse()
