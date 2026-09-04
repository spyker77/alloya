import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select

from src.config import CONFIG
from src.enums.common import TaskSkipReasonEnum
from src.enums.notification import NotificationCategoryEnum, NotificationEventEnum
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership
from src.notifications.base import NotificationFacts, NotificationPayload
from src.notifications.dispatcher import deliver_to_channels, resolve_active_channels
from src.notifications.registry import event_spec
from src.services.email import SENTIMENT_RU
from src.taskiq import broker
from src.utils.phone import counterparty_number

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
    try:
        target_user = UUID(user_id)
        target_event = NotificationEventEnum(event)
    except ValueError as e:
        logger.warning(f"dispatch_notification_task_invalid_args: {e}")
        return {"status": "error", "message": str(e)}

    payload = NotificationPayload(
        event=target_event,
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        link=link,
    )

    async with db_context() as db:
        channels = await resolve_active_channels(db, [target_user])

    if not channels:
        spec = event_spec(target_event)
        if spec.category is NotificationCategoryEnum.TRANSACTIONAL:
            logger.warning(
                f"transactional_notification_undelivered: event={event} user={target_user} no_active_channel"
            )
            return {"status": "undelivered", "reason": TaskSkipReasonEnum.NO_CHANNELS, "results": {}}
        return {"status": "skipped", "reason": TaskSkipReasonEnum.NO_CHANNELS, "results": {}}

    results = (await deliver_to_channels(channels, payload)).get(target_user, {})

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
    try:
        target_call_id = UUID(call_id)
    except ValueError as e:
        logger.warning(f"notify_workspace_new_call_task_invalid_id: {e}")
        return {"status": "error", "message": str(e)}

    async with db_context() as db:
        call = (await db.execute(select(Call).where(Call.id == target_call_id))).scalar_one_or_none()
        if call is None:
            logger.warning(f"notify_workspace_new_call_task_call_not_found: {target_call_id}")
            return {"status": "error", "reason": TaskSkipReasonEnum.CALL_NOT_FOUND}

        member_ids = [
            row[0]
            for row in (
                await db.execute(
                    select(User.id)
                    .join(WorkspaceMembership, WorkspaceMembership.user_id == User.id)
                    .where(WorkspaceMembership.workspace_id == call.workspace_id, User.is_active)
                )
            ).all()
        ]

        if not member_ids:
            return {"status": "skipped", "reason": TaskSkipReasonEnum.NO_MEMBERS}

        link = CONFIG.call_url(call.id)
        sentiment_label = SENTIMENT_RU.get(call.sentiment.value, "—") if call.sentiment else "—"
        counterparty = counterparty_number(call.direction, call.called_number, call.outgoing_number)
        subject = f"Новый звонок · {counterparty}"
        body_text = (
            f"Длительность: {_format_duration(call.duration)}\n"
            f"Настроение: {sentiment_label}\n"
            f"Резюме: {call.summary or '—'}"
        )
        payload = NotificationPayload(
            event=NotificationEventEnum.NEW_CALL,
            subject=subject,
            body_text=body_text,
            link=link,
            facts=NotificationFacts(
                call_id=call.id,
                sentiment=call.sentiment.value if call.sentiment else None,
                outcome=call.outcome.value if call.outcome else None,
                direction=call.direction.value if call.direction else None,
                duration_seconds=call.duration,
            ),
        )

        channels = await resolve_active_channels(db, member_ids)

    results_map = await deliver_to_channels(channels, payload)
    delivered = {str(mid): {kind.value: ok for kind, ok in results_map.get(mid, {}).items()} for mid in member_ids}

    return {"status": "sent", "results": delivered}
