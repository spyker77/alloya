import asyncio
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
import orjson
from py_vapid import Vapid
from sqlalchemy import delete, select, update

from src.config import CONFIG
from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationEnrollmentEnum,
    NotificationEventEnum,
)
from src.enums.telephony import CallOutcomeEnum
from src.infrastructure.db import db_context
from src.models.push_subscription import PushSubscription
from src.notifications.base import (
    ChannelSpec,
    NotificationConfigError,
    NotificationDeliveryError,
    NotificationPayload,
)
from src.notifications.push.encryption import encrypt_for_subscription
from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

PUSH_TIMEOUT_SECONDS = 10.0
PUSH_RETRY_DELAY_SECONDS = 1.0
VAPID_TOKEN_TTL_SECONDS = 12 * 3600
DELIVERED_STATUSES = frozenset({200, 201, 202})
GONE_STATUSES = frozenset({404, 410})
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})


@dataclass(frozen=True)
class PushPolicy:
    title: str
    body: str
    url: str
    ttl_seconds: int
    urgency: str


PUSH_POLICIES: dict[NotificationEventEnum, PushPolicy] = {
    NotificationEventEnum.NEW_CALL: PushPolicy(
        "Новый звонок", "Ассистент завершил разговор", CONFIG.CALLS_URL, 3600, "high"
    ),
    NotificationEventEnum.DAILY_DIGEST: PushPolicy(
        "Итоги дня", "Сводка звонков за день готова", CONFIG.DASHBOARD_URL, 86400, "normal"
    ),
    NotificationEventEnum.BILLING_INVOICE_ISSUED: PushPolicy(
        "Счёт выставлен", "Счёт ждёт оплаты", CONFIG.BILLING_URL, 86400, "normal"
    ),
    NotificationEventEnum.BILLING_RENEWED: PushPolicy(
        "Подписка продлена", "Оплата прошла", CONFIG.BILLING_URL, 86400, "low"
    ),
    NotificationEventEnum.BILLING_PAST_DUE: PushPolicy(
        "Оплата не прошла", "Проверьте способ оплаты", CONFIG.BILLING_URL, 86400, "high"
    ),
    NotificationEventEnum.BILLING_CANCELLED: PushPolicy(
        "Подписка отменена", "Подробности в разделе оплаты", CONFIG.BILLING_URL, 86400, "normal"
    ),
    NotificationEventEnum.BALANCE_LOW: PushPolicy(
        "Баланс заканчивается",
        "Пополните баланс для звонков сверх пакета и аренды номеров",
        CONFIG.BILLING_URL,
        86400,
        "high",
    ),
    NotificationEventEnum.PHONE_SUSPENDED: PushPolicy(
        "Номер приостановлен", "Входящие звонки не принимаются", CONFIG.NUMBERS_URL, 86400, "high"
    ),
    NotificationEventEnum.PHONE_RELEASED: PushPolicy(
        "Номер отключён", "Подробности в разделе номеров", CONFIG.NUMBERS_URL, 86400, "normal"
    ),
    NotificationEventEnum.PARTNER_TIER_PROMOTED: PushPolicy(
        "Новый уровень партнёрства", "Ваша комиссия выросла", CONFIG.PARTNER_URL, 86400, "low"
    ),
}

OUTCOME_BODIES: dict[CallOutcomeEnum, str] = {
    CallOutcomeEnum.RESOLVED: "Ассистент решил вопрос собеседника",
    CallOutcomeEnum.PARTIAL: "Вопрос пока не закрыт",
    CallOutcomeEnum.UNRESOLVED: "Ассистент не смог помочь собеседнику",
    CallOutcomeEnum.NO_CONNECTION: "Дозвониться не удалось",
    CallOutcomeEnum.ERROR: "Звонок прервался по технической причине",
    CallOutcomeEnum.ANALYSIS_FAILED: "Разговор состоялся, итог определить не удалось",
}


def push_message(payload: NotificationPayload) -> dict[str, object]:
    policy = PUSH_POLICIES[payload.event]
    call_id = str(payload.facts.call_id) if payload.facts.call_id else None
    body = policy.body
    if payload.event is NotificationEventEnum.NEW_CALL and payload.facts.outcome:
        body = OUTCOME_BODIES[CallOutcomeEnum(payload.facts.outcome)]
    url = CONFIG.call_url(call_id) if payload.event is NotificationEventEnum.NEW_CALL and call_id else policy.url
    path = urlsplit(url)._replace(scheme="", netloc="").geturl()
    tag = f"{payload.event.value}:{call_id or 'latest'}"
    return {
        "web_push": 8030,
        "notification": {
            "title": policy.title,
            "body": body,
            "tag": tag,
            "lang": "ru",
            "navigate": f"{url}{'&' if '?' in url else '?'}source=push",
            "app_badge": "1",
        },
        "event": payload.event.value,
        "call_id": call_id,
        "title": policy.title,
        "body": body,
        "url": path,
        "tag": tag,
    }


def push_configured() -> bool:
    return bool(CONFIG.VAPID_PRIVATE_KEY and CONFIG.VAPID_PUBLIC_KEY and CONFIG.VAPID_SUBJECT)


def vapid_headers(endpoint: str) -> dict[str, str]:
    origin = urlsplit(endpoint)
    claims = {
        "aud": f"{origin.scheme}://{origin.netloc}",
        "sub": CONFIG.VAPID_SUBJECT,
        "exp": int(time.time()) + VAPID_TOKEN_TTL_SECONDS,
    }
    return Vapid.from_string(CONFIG.VAPID_PRIVATE_KEY).sign(claims)


@dataclass(frozen=True, slots=True)
class PushTarget:
    id: UUID
    endpoint: str
    p256dh: str
    auth: str


async def push_to_subscription(
    http: httpx2.AsyncClient,
    subscription: PushTarget,
    message: bytes,
    policy: PushPolicy,
) -> int:
    body = encrypt_for_subscription(subscription.p256dh, subscription.auth, message)
    headers = vapid_headers(subscription.endpoint) | {
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(policy.ttl_seconds),
        "Urgency": policy.urgency,
    }
    response = await http.post(subscription.endpoint, content=body, headers=headers)
    if response.status_code in RETRYABLE_STATUSES:
        await asyncio.sleep(PUSH_RETRY_DELAY_SECONDS)
        response = await http.post(subscription.endpoint, content=body, headers=headers)
    return response.status_code


async def load_targets(user_id: UUID) -> list[PushTarget]:
    async with db_context() as db:
        rows = (await db.execute(select(PushSubscription).where(PushSubscription.user_id == user_id))).scalars()
        return [PushTarget(id=row.id, endpoint=row.endpoint, p256dh=row.p256dh, auth=row.auth) for row in rows]


async def record_outcomes(delivered: list[UUID], gone: list[UUID]) -> None:
    if not delivered and not gone:
        return
    async with db_context() as db:
        if delivered:
            await db.execute(
                update(PushSubscription).where(PushSubscription.id.in_(delivered)).values(last_used_at=utcnow())
            )
        if gone:
            await db.execute(delete(PushSubscription).where(PushSubscription.id.in_(gone)))
        await db.commit()


async def send(destination: str, payload: NotificationPayload) -> bool:
    if not push_configured():
        raise NotificationConfigError("VAPID keys are not configured")
    try:
        user_id = UUID(destination)
    except ValueError as exc:
        raise NotificationDeliveryError("push destination is not a user id") from exc
    policy = PUSH_POLICIES[payload.event]
    message = orjson.dumps(push_message(payload))

    targets = await load_targets(user_id)
    if not targets:
        raise NotificationDeliveryError("no push subscriptions for this user")

    delivered: list[UUID] = []
    gone: list[UUID] = []
    async with httpx2.AsyncClient(timeout=PUSH_TIMEOUT_SECONDS, transport=SafeResolvingTransport()) as http:
        for target in targets:
            try:
                status = await push_to_subscription(http, target, message, policy)
            except (httpx2.HTTPError, UnsafeUrlError, ValueError) as exc:
                logger.warning(f"push delivery failed for user {user_id}: {exc}")
                continue
            if status in DELIVERED_STATUSES:
                delivered.append(target.id)
            elif status in GONE_STATUSES:
                gone.append(target.id)
            else:
                logger.warning(f"push service answered {status} for user {user_id}")

    await record_outcomes(delivered, gone)
    return bool(delivered)


SPEC = ChannelSpec(
    kind=NotificationChannelKindEnum.PUSH,
    name_i18n_key="notifications_channel_push_name",
    description_i18n_key="notifications_channel_push_description",
    enrollment=NotificationEnrollmentEnum.BROWSER,
    sender=send,
)
