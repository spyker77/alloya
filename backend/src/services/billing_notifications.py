import logging
from uuid import UUID

from src.config import CONFIG
from src.enums.billing import PaymentProviderEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.payments.base import WIRE_PROVIDERS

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


async def notify_dunning_started(owner_id: UUID | None, provider: PaymentProviderEnum) -> None:
    if provider in WIRE_PROVIDERS:
        subject = "Счёт за подписку не оплачен"
        body_text = (
            "Счёт за продление подписки не оплачен. Оплатите его в личном кабинете, чтобы обслуживание не прерывалось."
        )
    else:
        subject = "Не удалось продлить подписку"
        body_text = (
            "Платёж по сохранённой карте отклонён банком. Мы попробуем ещё раз, "
            "а быстрее всего — оплатить продление в личном кабинете: карта привяжется заново."
        )
    await notify_billing_event(
        owner_id,
        NotificationEventEnum.BILLING_PAST_DUE,
        subject,
        body_text,
        link=CONFIG.BILLING_URL,
    )
