import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.config import CONFIG
from src.enums.common import TaskSkipReasonEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.user import User
from src.notifications.base import NotificationPayload
from src.notifications.dispatcher import dispatch_to_user
from src.taskiq import broker

logger = logging.getLogger(__name__)


@broker.task
async def dispatch_notification_task(
    user_id: str,
    event: str,
    subject: str,
    body_text: str,
    body_html: str | None = None,
    link: str | None = None,
) -> dict[str, Any]:
    # Args are strings (not enum/UUID): TaskIQ serializes as JSON; conversion
    # happens worker-side so an unknown event value doesn't poison the queue.
    try:
        target_user = UUID(user_id)
        target_event = NotificationEventEnum(event)
    except ValueError as exc:
        logger.warning("dispatch_notification_task_invalid_args: %s", exc)
        return {"status": "error", "message": str(exc)}

    payload = NotificationPayload(
        event=target_event,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        link=link,
    )

    async with db_context() as db:
        results = await dispatch_to_user(db, target_user, payload)

    return {
        "status": "sent",
        "results": {kind.value: ok for kind, ok in results.items()},
    }


def _format_duration(seconds: int | None) -> str:
    if not seconds:
        return "0 сек"
    minutes, secs = divmod(int(seconds), 60)
    if minutes == 0:
        return f"{secs} сек"
    return f"{minutes} мин {secs} сек"


@broker.task
async def notify_workspace_new_call_task(call_id: str) -> dict[str, Any]:
    # Members without any enrolled bot channel still get email (auto-bound
    # at user creation) — baseline coverage is opt-out, not opt-in.
    try:
        target_call_id = UUID(call_id)
    except ValueError as exc:
        logger.warning("notify_workspace_new_call_task_invalid_id: %s", exc)
        return {"status": "error", "message": str(exc)}

    async with db_context() as db:
        call = (await db.execute(select(Call).where(Call.id == target_call_id))).scalar_one_or_none()
        if call is None:
            logger.warning("notify_workspace_new_call_task_call_not_found: %s", target_call_id)
            return {"status": "error", "reason": TaskSkipReasonEnum.CALL_NOT_FOUND}

        member_ids = [
            row[0] for row in (await db.execute(select(User.id).where(User.workspace_id == call.workspace_id))).all()
        ]

        if not member_ids:
            return {"status": "skipped", "reason": TaskSkipReasonEnum.NO_MEMBERS}

        base_url = CONFIG.ALLOWED_ORIGINS[0] if CONFIG.ALLOWED_ORIGINS else ""
        link = f"{base_url}/dashboard/calls/{call.id}" if base_url else None
        sentiment_label = call.sentiment.value if call.sentiment else "—"
        subject = f"Новый звонок · {call.called_number}"
        body_text = (
            f"Длительность: {_format_duration(call.duration)}\n"
            f"Тональность: {sentiment_label}\n"
            f"Резюме: {call.summary or '—'}"
        )
        payload = NotificationPayload(
            event=NotificationEventEnum.NEW_CALL,
            subject=subject,
            body_text=body_text,
            link=link,
        )

        delivered: dict[str, dict[str, bool]] = {}
        for member_id in member_ids:
            results = await dispatch_to_user(db, member_id, payload)
            delivered[str(member_id)] = {kind.value: ok for kind, ok in results.items()}

    return {"status": "sent", "results": delivered}
