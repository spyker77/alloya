import logging
from uuid import UUID

from src.config import CONFIG
from src.enums.billing import PaymentProviderEnum
from src.enums.common import CurrencyEnum
from src.enums.notification import NotificationEventEnum
from src.infrastructure.payments.base import WIRE_PROVIDERS
from src.utils.currency import format_amount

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


async def notify_phone_suspended(
    owner_id: UUID | None,
    phone_number: str,
    fee_minor: int,
    currency: CurrencyEnum,
    grace_days: int,
    unpaid_subscription: bool,
) -> None:
    cause = (
        "подписка не действует"
        if unpaid_subscription
        else f"на балансе не хватило {format_amount(fee_minor, currency)} на продление"
    )
    body_text = (
        f"Номер {phone_number} приостановлен: {cause}. Входящие звонки на него не принимаются. "
        f"У вас {grace_days} дней, чтобы восстановить его: пополните баланс или оплатите подписку — "
        "номер вернётся в работу автоматически. После этого срока он будет отключён."
    )
    await notify_billing_event(
        owner_id,
        NotificationEventEnum.PHONE_SUSPENDED,
        f"Номер {phone_number} приостановлен",
        body_text,
        link=CONFIG.NUMBERS_URL,
    )


async def notify_phone_released(owner_id: UUID | None, phone_number: str, grace_days: int) -> None:
    body_text = (
        f"Номер {phone_number} отключён: он оставался приостановленным дольше {grace_days} дней. "
        "Звонки на него больше не поступают. Чтобы получить новый номер, подключите его в разделе «Номера»."
    )
    await notify_billing_event(
        owner_id,
        NotificationEventEnum.PHONE_RELEASED,
        f"Номер {phone_number} отключён",
        body_text,
        link=CONFIG.NUMBERS_URL,
    )


async def notify_dunning_started(owner_id: UUID | None, provider: PaymentProviderEnum, declined: bool) -> None:
    if provider in WIRE_PROVIDERS:
        subject = "Счёт за подписку не оплачен"
        body_text = (
            "Счёт за продление подписки не оплачен. Оплатите его в личном кабинете, чтобы обслуживание не прерывалось."
        )
    else:
        subject = "Не удалось продлить подписку"
        failure = (
            "Платёж по сохранённой карте отклонён банком."
            if declined
            else "Не удалось списать оплату с сохранённой карты."
        )
        body_text = (
            f"{failure} Мы попробуем ещё раз, а быстрее всего — оплатить продление в личном кабинете: "
            "карта привяжется заново."
        )
    await notify_billing_event(
        owner_id,
        NotificationEventEnum.BILLING_PAST_DUE,
        subject,
        body_text,
        link=CONFIG.BILLING_URL,
    )
