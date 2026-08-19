import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import SubscriptionStatusEnum
from src.enums.notification import NotificationEventEnum
from src.models.billing import Subscription
from src.models.phone_number import PhoneNumber
from src.services.phone_number import PhoneNumberService
from src.services.subscription_state import transition
from src.services.workspace import get_workspace_owner
from src.taskiq.tasks.notification import dispatch_notification_task
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


async def notify_billing_event(
    owner_id: UUID | None,
    event: NotificationEventEnum,
    subject: str,
    body_text: str,
) -> None:
    if owner_id is None:
        logger.warning(f"billing_notification_skipped_no_owner: event={event.value}")
        return

    try:
        await dispatch_notification_task.kiq(
            user_id=str(owner_id),
            event=event.value,
            subject=subject,
            body_text=body_text,
            link=CONFIG.BILLING_URL,
        )
    except Exception:
        logger.warning(f"billing_notification_enqueue_failed: event={event.value} user={owner_id}", exc_info=True)


def cancellation_message(released_count: int) -> tuple[str, str]:
    subject = "Подписка завершена"
    numbers = (
        f" Арендованные номера ({released_count}) освобождены — при возобновлении подписки их нужно будет "
        "подключить заново."
        if released_count
        else ""
    )
    body = (
        "Подписка завершена, звонки больше не обслуживаются."
        f"{numbers}"
        " Чтобы продолжить, оформите тариф в личном кабинете."
    )
    return subject, body


async def cancel_subscription(
    db: AsyncSession,
    subscription: Subscription,
    reason: str,
) -> list[PhoneNumber]:
    if subscription.cancelled_at is not None:
        logger.info(f"Subscription {subscription.id} already cancelled — skipping ({reason})")
        return []

    workspace_id = subscription.workspace_id
    transition(subscription, SubscriptionStatusEnum.CANCELLED, reason)
    subscription.cancelled_at = utcnow()
    subscription.next_retry_at = None
    released = await PhoneNumberService(db).release_workspace_rented_phones(workspace_id)

    owner = await get_workspace_owner(db, workspace_id)
    subject, body = cancellation_message(len(released))
    await notify_billing_event(owner.id if owner else None, NotificationEventEnum.BILLING_CANCELLED, subject, body)

    logger.info(f"Subscription {subscription.id} cancelled ({reason}), released {len(released)} phone(s)")
    return released
