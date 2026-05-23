import logging

from fastapi import APIRouter

from src.dependencies import ConsentSvc
from src.enums.consent import ConsentSourceEnum, ConsentTypeEnum
from src.schemas.contact import ContactMessageCreate, ContactMessageResponse
from src.security.bot_traps import looks_like_bot
from src.taskiq.tasks.email import send_contact_form_notification_task

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/contact", tags=["contact"])


@router.post("")
async def submit_contact_form(payload: ContactMessageCreate, consent_service: ConsentSvc) -> ContactMessageResponse:
    """Публичная контактная форма сайта."""
    if reason := looks_like_bot(payload):
        # Silent 200 — never give bots a learning signal.
        logger.warning(f"contact_form_dropped reason={reason}")
        return ContactMessageResponse()

    await consent_service.record(
        consent_type=ConsentTypeEnum.PD_PROCESSING,
        granted=True,
        source=ConsentSourceEnum.CONTACT_FORM,
        subject_email=payload.email,
    )

    await send_contact_form_notification_task.kiq(
        sender_name=payload.name.strip(),
        sender_email=payload.email,
        message=payload.message.strip(),
    )
    logger.info("Contact form submission queued")

    return ContactMessageResponse()
