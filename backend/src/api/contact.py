import logging
import time

from fastapi import APIRouter

from src.schemas.contact import ContactMessageCreate, ContactMessageResponse
from src.taskiq.tasks.email import send_contact_form_notification_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/contact", tags=["contact"])

# Under 2s (three fields + click) → bot; silently dropped.
_MIN_FILL_TIME_MS = 2_000


@router.post("")
async def submit_contact_form(payload: ContactMessageCreate) -> ContactMessageResponse:
    """Публичная контактная форма сайта."""
    # Defences: Caddy rate-limit, honeypot (`website`), 2s submit timer, Pydantic validation.
    # Honeypot — bot auto-filled the hidden field.
    if payload.website:
        logger.info("Contact form honeypot tripped — dropping submission")
        return ContactMessageResponse()

    # Submit-timing guard — no human fills 3 fields in under 2s.
    if payload.rendered_at_ms is not None:
        now_ms = int(time.time() * 1000)
        elapsed_ms = now_ms - payload.rendered_at_ms
        if 0 <= elapsed_ms < _MIN_FILL_TIME_MS:
            logger.info(f"Contact form submit-timing guard tripped ({elapsed_ms}ms) — dropping submission")
            return ContactMessageResponse()

    await send_contact_form_notification_task.kiq(
        sender_name=payload.name.strip(),
        sender_email=str(payload.email),
        message=payload.message.strip(),
    )
    logger.info("Contact form submission queued")

    return ContactMessageResponse()
