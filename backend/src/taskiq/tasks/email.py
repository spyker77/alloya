import logging
from datetime import timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.config import CONFIG
from src.enums.telephony import CallStatusEnum, SentimentEnum
from src.infrastructure.db import db_context
from src.infrastructure.storage import get_file_url
from src.models.call import Call
from src.models.workspace import Workspace
from src.security.jwt import VERIFY_TOKEN_TTL
from src.services.email import (
    RU_MONTHS_GENITIVE,
    send_contact_form_notification,
    send_daily_digest_email,
    send_erasure_confirmation_email,
    send_invitation_email,
    send_invoice_request_notification,
    send_password_reset_email,
    send_transcript_email,
    send_verification_email,
)
from src.taskiq import broker
from src.utils.phone import counterparty_number
from src.utils.time_utils import current_business_time, from_iso, local_day_end, local_day_start

logger = logging.getLogger(__name__)


@broker.task
async def send_transcript_email_task(call_id: str, recipients: list[str]) -> dict[str, Any]:
    job_id = UUID(call_id)
    logger.info(f"Sending transcript email for call {job_id}")

    if not recipients:
        return {"status": "skipped", "message": "Получатели не настроены"}

    async with db_context() as db:
        result = await db.execute(
            select(Call).options(joinedload(Call.messages), joinedload(Call.assistant)).where(Call.id == job_id)
        )
        call = result.unique().scalar_one_or_none()

        if not call:
            logger.error(f"Call {job_id} not found for transcript email")
            return {"status": "error", "message": "Звонок не найден"}

        recording_key = call.recording_key
        messages = [
            {"speaker": message.speaker, "content": message.content}
            for message in sorted(call.messages, key=lambda m: m.sequence)
        ]
        assistant_config = call.assistant_config or {}
        assistant_name = assistant_config.get("name") or "Assistant"
        direction = call.direction.value
        counterparty = counterparty_number(call.direction, call.called_number, call.outgoing_number)
        duration = call.duration
        call_date = call.created_at
        summary = call.summary
        sentiment = call.sentiment

    try:
        recording_url = None
        if recording_key:
            recording_url = await get_file_url(recording_key, expires_in=int(timedelta(days=7).total_seconds()))

        success = await send_transcript_email(
            to_emails=recipients,
            call_id=job_id,
            assistant_name=assistant_name,
            direction=direction,
            counterparty_number=counterparty,
            duration=duration,
            call_date=call_date,
            summary=summary,
            sentiment=sentiment,
            messages=messages,
            recording_url=recording_url,
        )

        if success:
            logger.info(f"Transcript email sent for call {job_id} ({len(recipients)} recipients)")
            return {"status": "sent", "recipients": recipients}
        else:
            logger.warning(f"Failed to send transcript email for call {job_id}")
            return {"status": "failed", "message": "Не удалось отправить письмо"}

    except Exception as e:
        logger.exception(f"Error sending transcript email for call {job_id}")
        return {"status": "error", "message": str(e)}


@broker.task(retry_on_error=True, max_retries=3)
async def send_invitation_email_task(
    to_email: str,
    workspace_name: str,
    inviter_name: str,
    role: str,
    invite_code: str,
    expires_at_iso: str | None = None,
    max_uses: int | None = None,
) -> dict[str, Any]:
    # Onboarding-critical: raise on failure so a transient outage retries (idempotent resend).
    logger.info(f"Sending invitation email for workspace {workspace_name}")
    invite_url = CONFIG.invite_url(invite_code)
    expires_at = from_iso(expires_at_iso) if expires_at_iso else None

    success = await send_invitation_email(
        to_email=to_email,
        workspace_name=workspace_name,
        inviter_name=inviter_name,
        role=role,
        invite_code=invite_code,
        invite_url=invite_url,
        expires_at=expires_at,
        max_uses=max_uses,
    )
    if not success:
        raise RuntimeError(f"Invitation email for workspace {workspace_name} failed — retrying")
    logger.info(f"Invitation email sent for workspace {workspace_name}")
    return {"status": "sent"}


@broker.task
async def send_invoice_request_notification_task(
    workspace_id: str,
    workspace_name: str,
    entity_name: str,
    tax_id: str,
    contact_email: str,
    requester_email: str,
) -> dict[str, Any]:
    try:
        success = await send_invoice_request_notification(
            to_email=CONFIG.EMAIL_OPS,
            workspace_id=workspace_id,
            workspace_name=workspace_name,
            entity_name=entity_name,
            tax_id=tax_id,
            contact_email=contact_email,
            requester_email=requester_email,
        )
        if success:
            logger.info(f"Invoice request notification sent for workspace {workspace_id}")
            return {"status": "sent"}
        logger.warning(f"Failed to send invoice request notification for workspace {workspace_id}")
        return {"status": "failed", "message": "Не удалось отправить письмо"}
    except Exception as e:
        logger.exception(f"Error sending invoice request notification for workspace {workspace_id}")
        return {"status": "error", "message": str(e)}


@broker.task
async def send_contact_form_notification_task(sender_name: str, sender_email: str, message: str) -> dict[str, Any]:
    try:
        success = await send_contact_form_notification(
            to_email=CONFIG.EMAIL_OPS,
            sender_name=sender_name,
            sender_email=sender_email,
            message=message,
        )
        if success:
            logger.info("Contact form submission relayed")
            return {"status": "sent"}
        logger.warning("Failed to relay contact form submission")
        return {"status": "failed", "message": "Не удалось отправить письмо"}
    except Exception as e:
        logger.exception("Error relaying contact form submission")
        return {"status": "error", "message": str(e)}


@broker.task(retry_on_error=True, max_retries=3)
async def send_erasure_confirmation_email_task(
    to_email: str,
    workspace_name: str,
    phone_number: str,
    requested_by: str,
    calls_deleted: int,
    recordings_deleted: int,
    campaigns_scrubbed: int = 0,
) -> dict[str, Any]:
    # 152-ФЗ ст. 21 erasure confirmation is a legal obligation — raise on failure so the
    # retry middleware re-attempts a transient SMTP/provider outage (idempotent resend).
    success = await send_erasure_confirmation_email(
        to_email=to_email,
        workspace_name=workspace_name,
        phone_number=phone_number,
        requested_by=requested_by,
        calls_deleted=calls_deleted,
        recordings_deleted=recordings_deleted,
        campaigns_scrubbed=campaigns_scrubbed,
    )
    if not success:
        raise RuntimeError(f"Erasure confirmation email to {to_email} failed — retrying")
    logger.info(f"Erasure confirmation email sent to {to_email}")
    return {"status": "sent"}


@broker.task(retry_on_error=True, max_retries=3)
async def send_password_reset_email_task(to_email: str, reset_token: str) -> dict[str, Any]:
    # Security-critical: raise on failure so a transient outage retries (the token TTL still bounds it).
    logger.info("Sending password reset email")
    reset_url = CONFIG.password_reset_url(reset_token)

    success = await send_password_reset_email(to_email=to_email, reset_url=reset_url, expires_in_minutes=30)
    if not success:
        raise RuntimeError("Password reset email failed — retrying")
    logger.info("Password reset email sent")
    return {"status": "sent"}


@broker.task(retry_on_error=True, max_retries=3)
async def send_verification_email_task(to_email: str, verify_token: str) -> dict[str, Any]:
    logger.info("Sending verification email")
    verify_url = CONFIG.verify_email_url(verify_token)

    expires_in_hours = int(VERIFY_TOKEN_TTL.total_seconds() // 3600)
    success = await send_verification_email(to_email=to_email, verify_url=verify_url, expires_in_hours=expires_in_hours)
    if not success:
        raise RuntimeError("Verification email failed — retrying")
    logger.info("Verification email sent")
    return {"status": "sent"}


@broker.task
async def send_daily_digest_task(workspace_id: str, to_emails: list[str]) -> dict[str, Any]:
    ws_id = UUID(workspace_id)
    logger.info(f"Sending daily digest for workspace {ws_id}")

    async with db_context() as db:
        result = await db.execute(select(Workspace).where(Workspace.id == ws_id))
        workspace = result.scalar_one_or_none()

        if not workspace:
            logger.error(f"Workspace {ws_id} not found for daily digest")
            return {"status": "error", "message": "Рабочее пространство не найдено"}

        workspace_name = workspace.name
        yesterday = current_business_time().date() - timedelta(days=1)  # LOCAL «yesterday», not UTC

        result = await db.execute(
            select(Call)
            .options(joinedload(Call.assistant))
            .where(
                Call.workspace_id == ws_id,
                Call.created_at >= local_day_start(yesterday, CONFIG.TIMEZONE),
                Call.created_at < local_day_end(yesterday, CONFIG.TIMEZONE),
                Call.status == CallStatusEnum.COMPLETED,
            )
            .order_by(Call.created_at.desc())
        )
        calls = list(result.unique().scalars().all())

        if not calls:
            logger.info(f"No calls yesterday for workspace {ws_id}, skipping digest")
            return {"status": "skipped", "message": "No calls to report"}

        total_calls = len(calls)
        total_duration = sum(c.duration or 0 for c in calls)
        avg_duration = total_duration // total_calls if total_calls > 0 else 0
        success_rate = 100.0

        sentiment_positive = sum(1 for c in calls if c.sentiment == SentimentEnum.POSITIVE)
        sentiment_neutral = sum(1 for c in calls if c.sentiment == SentimentEnum.NEUTRAL)
        sentiment_negative = sum(1 for c in calls if c.sentiment == SentimentEnum.NEGATIVE)

        call_data = [
            {
                "phone_number": counterparty_number(c.direction, c.called_number, c.outgoing_number),
                "assistant_name": c.assistant.name if c.assistant else "Unknown",
                "time": c.created_at.astimezone(ZoneInfo(CONFIG.TIMEZONE)).strftime("%H:%M"),
                "duration": c.duration or 0,
                "sentiment": c.sentiment.value if c.sentiment else None,
            }
            for c in calls[:10]
        ]

    try:
        dashboard_url = CONFIG.CALLS_URL

        success = await send_daily_digest_email(
            to_emails=to_emails,
            workspace_name=workspace_name,
            date_range=f"{yesterday.day} {RU_MONTHS_GENITIVE[yesterday.month - 1]} {yesterday.year}",  # RU, not English
            total_calls=total_calls,
            total_duration=total_duration,
            avg_duration=avg_duration,
            success_rate=success_rate,
            sentiment_positive=sentiment_positive,
            sentiment_neutral=sentiment_neutral,
            sentiment_negative=sentiment_negative,
            calls=call_data,
            dashboard_url=dashboard_url,
        )

        if success:
            logger.info(f"Daily digest sent for workspace {ws_id} ({len(to_emails)} recipients)")
            return {"status": "sent", "recipients": to_emails, "call_count": total_calls}
        else:
            logger.warning(f"Failed to send daily digest for workspace {ws_id}")
            return {"status": "failed", "message": "Не удалось отправить письмо"}

    except Exception as e:
        logger.exception(f"Error sending daily digest for workspace {ws_id}")
        return {"status": "error", "message": str(e)}
