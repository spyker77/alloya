import logging
from uuid import UUID

from src.enums.notification import NotificationEventEnum

logger = logging.getLogger(__name__)


async def notify_billing_event(
    owner_id: UUID | None,
    event: NotificationEventEnum,
    subject: str,
    body_text: str,
    link: str,
) -> None:
    if owner_id is None:
        logger.warning(f"billing_notification_skipped_no_owner: event={event.value}")
        return

    from src.taskiq.tasks.notification import dispatch_notification_task

    try:
        await dispatch_notification_task.kiq(
            user_id=str(owner_id),
            event=event.value,
            subject=subject,
            body_text=body_text,
            link=link,
        )
    except Exception:
        logger.warning(f"billing_notification_enqueue_failed: event={event.value} user={owner_id}", exc_info=True)
