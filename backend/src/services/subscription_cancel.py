import logging
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import SubscriptionStatusEnum
from src.enums.notification import NotificationEventEnum
from src.models.billing import Subscription
from src.models.phone_number import PhoneNumber
from src.services.billing_notifications import notify_billing_event
from src.services.phone_number import PhoneNumberService
from src.services.subscription_schedule import clear_scheduled_plan_change
from src.services.subscription_state import hold_until, suspend_access, transition
from src.services.workspace import get_workspace_owner
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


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


def suspension_message(deadline: datetime) -> tuple[str, str]:
    subject = "Доступ приостановлен — требуется оплата"
    body = (
        "Оплата подписки не поступила, поэтому звонки остановлены, а арендованные номера приостановлены. "
        f"Оплатите подписку в личном кабинете до {deadline:%d.%m.%Y} — обслуживание и номера вернутся сразу после оплаты. "
        "Если оплата не поступит, подписка будет завершена, а номера отключены."
    )
    return subject, body


async def suspend_subscription(db: AsyncSession, subscription: Subscription, reason: str) -> list[PhoneNumber]:
    now = utcnow()
    if subscription.status is SubscriptionStatusEnum.ACTIVE:
        transition(subscription, SubscriptionStatusEnum.PAST_DUE, reason)
    deadline, newly = suspend_access(subscription, now)
    workspace_id = subscription.workspace_id
    suspended = await PhoneNumberService(db).suspend_workspace_rented_phones(workspace_id, deadline)
    if newly:
        owner = await get_workspace_owner(db, workspace_id)
        subject, body = suspension_message(deadline)
        await notify_billing_event(
            owner.id if owner else None,
            NotificationEventEnum.BILLING_PAST_DUE,
            subject,
            body,
            link=CONFIG.BILLING_URL,
        )
    logger.warning(
        f"Subscription {subscription.id} access suspended ({reason}); termination on {deadline.isoformat()} "
        f"unless paid, {len(suspended)} phone(s) held"
    )
    return suspended


async def cancel_subscription(db: AsyncSession, subscription: Subscription, reason: str) -> list[PhoneNumber]:
    if subscription.status is SubscriptionStatusEnum.CANCELLED:
        logger.info(f"Subscription {subscription.id} already cancelled — skipping ({reason})")
        return []

    workspace_id = subscription.workspace_id
    transition(subscription, SubscriptionStatusEnum.CANCELLED, reason)
    subscription.cancelled_at = utcnow()
    hold_until(subscription, None)
    clear_scheduled_plan_change(subscription)
    subscription.provider_token = None
    released = await PhoneNumberService(db).release_workspace_rented_phones(workspace_id)

    owner = await get_workspace_owner(db, workspace_id)
    subject, body = cancellation_message(len(released))
    await notify_billing_event(
        owner.id if owner else None,
        NotificationEventEnum.BILLING_CANCELLED,
        subject,
        body,
        link=CONFIG.BILLING_URL,
    )

    logger.info(f"Subscription {subscription.id} cancelled ({reason}), released {len(released)} phone(s)")
    return released
