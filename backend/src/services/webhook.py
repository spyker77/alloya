import asyncio
import base64
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx2
import orjson
from fastapi import Depends
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.enums.campaign import CAMPAIGN_TERMINAL_STATUSES, CampaignStatusEnum
from src.enums.integration import IntegrationStatusEnum
from src.enums.telephony import CALL_TERMINAL_STATUSES, CallStatusEnum
from src.enums.webhook import WebhookDeliveryStatusEnum, WebhookEndpointStatusEnum, WebhookEventTypeEnum
from src.infrastructure.db import get_db, lock_rows_skipping_locked
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.billing import LOW_BALANCE_THRESHOLD_MINOR, Subscription
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.integration import IntegrationConnection
from src.models.phone_number import PhoneNumber
from src.models.webhook import WebhookDelivery, WebhookEndpoint, WebhookEvent
from src.services.phone_number_state import CUSTOMER_VISIBLE_STATUSES
from src.services.subscription_period import effective_plan
from src.utils.phone import counterparty_number
from src.utils.ssrf import SafeResolvingTransport, UnsafeUrlError, assert_safe_url
from src.utils.time_utils import utcnow
from src.utils.webhook_signing import (
    SIGNATURE_HEADER,
    STANDARD_ID_HEADER,
    STANDARD_SECRET_PREFIX,
    STANDARD_SIGNATURE_HEADER,
    STANDARD_TIMESTAMP_HEADER,
    TIMESTAMP_HEADER,
    compute_signature,
    standard_signature,
)

logger = logging.getLogger(__name__)

API_VERSION = "2026-08-31"
SECRET_BYTES = 32
DELIVERY_TIMEOUT_SECONDS = 10.0
DELIVERY_BATCH = 100
SEND_CONCURRENCY = 10
DELIVERY_LEASE = timedelta(seconds=DELIVERY_BATCH * DELIVERY_TIMEOUT_SECONDS * 2)
RETRY_DELAYS_SECONDS = (60, 300, 1800, 7200, 43200)
MAX_ATTEMPTS = len(RETRY_DELAYS_SECONDS) + 1
BACKFILL_HORIZON = timedelta(hours=24)
ROTATION_GRACE = timedelta(hours=24)


async def kick_webhook_dispatch() -> None:
    from src.taskiq.tasks.webhook import dispatch_webhooks_task  # noqa: PLC0415 — the task module imports this one

    try:
        await dispatch_webhooks_task.kiq()
    except Exception:
        logger.warning("Webhook dispatch nudge failed; the cron sweep delivers instead", exc_info=True)


def new_secret() -> str:
    return STANDARD_SECRET_PREFIX + base64.b64encode(secrets.token_bytes(SECRET_BYTES)).decode()


def signing_secrets(endpoint: WebhookEndpoint, crypto: IntegrationCrypto) -> list[str]:
    current = crypto.decrypt_string(endpoint.encrypted_secret, version=endpoint.encryption_key_version)
    if (
        endpoint.encrypted_previous_secret is not None
        and endpoint.previous_secret_expires_at is not None
        and endpoint.previous_secret_expires_at > utcnow()
    ):
        return [current, crypto.decrypt_string(endpoint.encrypted_previous_secret)]
    return [current]


def signature_headers(secrets_for: list[str], event_id: str, body: bytes, at: datetime) -> dict[str, str]:
    timestamp = str(int(at.timestamp()))
    return {
        STANDARD_ID_HEADER: event_id,
        STANDARD_TIMESTAMP_HEADER: timestamp,
        STANDARD_SIGNATURE_HEADER: " ".join(standard_signature(s, event_id, timestamp, body) for s in secrets_for),
        TIMESTAMP_HEADER: timestamp,
        SIGNATURE_HEADER: compute_signature(secrets_for[0], timestamp, body),
        "Content-Type": "application/json",
        "User-Agent": "alloya-webhooks/1",
    }


def _identity(call: Call) -> dict[str, Any]:
    return {
        "call_id": str(call.id),
        "status": call.status.value,
        "direction": call.direction.value,
        "counterparty_number": counterparty_number(call.direction, call.called_number, call.outgoing_number),
        "assistant_id": str(call.assistant_id) if call.assistant_id else None,
        "started_at": call.started_at.isoformat() if call.started_at else None,
    }


def call_started_payload(call: Call) -> dict[str, Any]:
    return _identity(call)


def call_finished_payload(call: Call) -> dict[str, Any]:
    return {
        **_identity(call),
        "ended_at": call.ended_at.isoformat() if call.ended_at else None,
        "duration": call.duration or 0,
        "end_call_reason": call.end_call_reason.value if call.end_call_reason else None,
    }


def call_analyzed_payload(call: Call) -> dict[str, Any]:
    return {
        **_identity(call),
        "duration": call.duration or 0,
        "outcome": call.outcome.value if call.outcome else None,
        "outcome_summary": call.outcome_summary,
        "extracted_data": call.outcome_extracted_data,
        "summary": call.summary,
        "sentiment": call.sentiment.value if call.sentiment else None,
        "sentiment_score": call.sentiment_score,
    }


def _campaign_identity(campaign: Campaign) -> dict[str, Any]:
    return {
        "campaign_id": str(campaign.id),
        "name": campaign.name,
        "status": campaign.status.value,
        "assistant_id": str(campaign.assistant_id),
        "started_at": campaign.started_at.isoformat() if campaign.started_at else None,
        "planned_calls": len(campaign.call_list or []),
    }


def campaign_started_payload(campaign: Campaign) -> dict[str, Any]:
    return _campaign_identity(campaign)


def campaign_paused_payload(campaign: Campaign) -> dict[str, Any]:
    return {
        **_campaign_identity(campaign),
        "paused_at": campaign.paused_at.isoformat() if campaign.paused_at else None,
        "paused_reason": campaign.paused_reason,
        "paused_by_system": campaign.paused_reason is not None,
    }


def campaign_finished_payload(campaign: Campaign) -> dict[str, Any]:
    return {
        **_campaign_identity(campaign),
        "completed_at": campaign.completed_at.isoformat() if campaign.completed_at else None,
    }


def subscription_status_changed_payload(subscription: Subscription) -> dict[str, Any]:
    return {
        "subscription_id": str(subscription.id),
        "status": subscription.status.value,
        "reason": subscription.status_reason,
        "plan": effective_plan(subscription, utcnow()).slug,
        "currency": subscription.plan.currency.value,
        "current_period_end": (
            subscription.current_period_end.isoformat() if subscription.current_period_end else None
        ),
    }


def phone_number_status_changed_payload(phone: PhoneNumber) -> dict[str, Any]:
    return {
        "phone_number_id": str(phone.id),
        "number": phone.phone_number,
        "status": phone.status.value,
        "reason": phone.status_reason,
        "suspended_until": phone.suspended_until.isoformat() if phone.suspended_until else None,
    }


def integration_status_changed_payload(connection: IntegrationConnection) -> dict[str, Any]:
    return {
        "connection_id": str(connection.id),
        "provider": connection.provider.value,
        "status": connection.status.value,
        "reason": connection.status_reason,
        "needs_reauth": connection.status is IntegrationStatusEnum.NEEDS_REAUTH,
    }


def balance_low_payload(subscription: Subscription) -> dict[str, Any]:
    return {
        "subscription_id": str(subscription.id),
        "credit_balance_minor": subscription.credit_balance,
        "threshold_minor": LOW_BALANCE_THRESHOLD_MINOR,
        "currency": subscription.plan.currency.value,
        "status": subscription.status.value,
    }


@dataclass(frozen=True)
class EventSpec:
    event_type: WebhookEventTypeEnum
    model: Any
    subject_column: str
    dated_by: Any
    natural_key: tuple[str, ...]
    dated_fallback: Any
    criteria: tuple
    options: tuple
    payload: Callable[[Any], dict[str, Any]]

    @property
    def repeats(self) -> bool:
        return "occurred_at" in self.natural_key

    @property
    def occurred_column(self) -> Any:
        return func.coalesce(self.dated_by, self.dated_fallback) if self.dated_fallback is not None else self.dated_by

    def occurred_value(self, row: Any) -> datetime:
        stamped = getattr(row, self.dated_by.key)
        if stamped is not None:
            return stamped
        return getattr(row, self.dated_fallback.key)


EVENT_SPECS = (
    EventSpec(
        event_type=WebhookEventTypeEnum.CALL_STARTED,
        model=Call,
        subject_column="call_id",
        dated_by=Call.started_at,
        natural_key=("call_id", "event_type"),
        dated_fallback=None,
        criteria=(Call.status == CallStatusEnum.PROCESSING,),
        options=(),
        payload=call_started_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.CALL_FINISHED,
        model=Call,
        subject_column="call_id",
        dated_by=Call.ended_at,
        natural_key=("call_id", "event_type"),
        dated_fallback=Call.updated_at,
        criteria=(Call.status.in_(tuple(CALL_TERMINAL_STATUSES)),),
        options=(),
        payload=call_finished_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.CALL_ANALYZED,
        model=Call,
        subject_column="call_id",
        dated_by=Call.ended_at,
        natural_key=("call_id", "event_type"),
        dated_fallback=None,
        criteria=(
            Call.status.in_(tuple(CALL_TERMINAL_STATUSES)),
            or_(Call.summary.isnot(None), Call.outcome.isnot(None)),
        ),
        options=(),
        payload=call_analyzed_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.CAMPAIGN_STARTED,
        model=Campaign,
        subject_column="campaign_id",
        dated_by=Campaign.started_at,
        natural_key=("campaign_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(Campaign.status.notin_((CampaignStatusEnum.DRAFT, CampaignStatusEnum.SCHEDULED)),),
        options=(),
        payload=campaign_started_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.CAMPAIGN_PAUSED,
        model=Campaign,
        subject_column="campaign_id",
        dated_by=Campaign.paused_at,
        natural_key=("campaign_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(Campaign.status == CampaignStatusEnum.PAUSED,),
        options=(),
        payload=campaign_paused_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.CAMPAIGN_FINISHED,
        model=Campaign,
        subject_column="campaign_id",
        dated_by=Campaign.completed_at,
        natural_key=("campaign_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(Campaign.status.in_(tuple(CAMPAIGN_TERMINAL_STATUSES)),),
        options=(),
        payload=campaign_finished_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.SUBSCRIPTION_STATUS_CHANGED,
        model=Subscription,
        subject_column="subscription_id",
        dated_by=Subscription.status_changed_at,
        natural_key=("subscription_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(),
        options=(selectinload(Subscription.plan), selectinload(Subscription.previous_plan)),
        payload=subscription_status_changed_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.PHONE_NUMBER_STATUS_CHANGED,
        model=PhoneNumber,
        subject_column="phone_number_id",
        dated_by=PhoneNumber.status_changed_at,
        natural_key=("phone_number_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(PhoneNumber.status.in_(tuple(CUSTOMER_VISIBLE_STATUSES)),),
        options=(),
        payload=phone_number_status_changed_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.INTEGRATION_STATUS_CHANGED,
        model=IntegrationConnection,
        subject_column="integration_connection_id",
        dated_by=IntegrationConnection.status_changed_at,
        natural_key=("integration_connection_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(),
        options=(),
        payload=integration_status_changed_payload,
    ),
    EventSpec(
        event_type=WebhookEventTypeEnum.BALANCE_LOW,
        model=Subscription,
        subject_column="subscription_id",
        dated_by=Subscription.low_balance_notified_at,
        natural_key=("subscription_id", "event_type", "occurred_at"),
        dated_fallback=None,
        criteria=(),
        options=(selectinload(Subscription.plan),),
        payload=balance_low_payload,
    ),
)


def envelope(event: WebhookEvent) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "type": event.event_type.value,
        "api_version": API_VERSION,
        "created_at": event.created_at.isoformat(),
        "data": event.payload,
    }


def wants(event_type: WebhookEventTypeEnum) -> Any:
    return or_(
        WebhookEndpoint.event_types.is_(None),
        WebhookEndpoint.event_types.contains([event_type.value]),
    )


async def materialize_events(db: AsyncSession, horizon: timedelta = BACKFILL_HORIZON) -> int:
    cutoff = utcnow() - horizon
    created = 0
    for spec in EVENT_SPECS:
        subject_column = getattr(WebhookEvent, spec.subject_column)
        subscribed = select(WebhookEndpoint.workspace_id).where(
            WebhookEndpoint.status == WebhookEndpointStatusEnum.ACTIVE,
            wants(spec.event_type),
        )
        criteria = [
            *spec.criteria,
            spec.model.workspace_id.in_(subscribed),
            spec.occurred_column.isnot(None),
            spec.occurred_column >= cutoff,
        ]
        if not spec.repeats:
            already = select(subject_column).where(
                WebhookEvent.event_type == spec.event_type,
                subject_column.isnot(None),
            )
            criteria.append(spec.model.id.notin_(already))
        query = select(spec.model).where(*criteria).options(*spec.options)
        rows = (await db.execute(query)).scalars().all()
        for row in rows:
            recorded = await db.execute(
                pg_insert(WebhookEvent)
                .values(
                    event_type=spec.event_type,
                    payload=spec.payload(row),
                    occurred_at=spec.occurred_value(row),
                    workspace_id=row.workspace_id,
                    **{spec.subject_column: row.id},
                )
                .on_conflict_do_nothing(
                    index_elements=list(spec.natural_key),
                    index_where=subject_column.isnot(None),
                )
            )
            created += recorded.rowcount or 0
    await db.commit()
    return created


async def fan_out_deliveries(db: AsyncSession) -> int:
    created = 0
    for event_type in WebhookEventTypeEnum:
        pairs = (
            await db.execute(
                select(WebhookEvent.id, WebhookEvent.workspace_id, WebhookEndpoint.id)
                .join(WebhookEndpoint, WebhookEndpoint.workspace_id == WebhookEvent.workspace_id)
                .where(
                    WebhookEvent.event_type == event_type,
                    WebhookEndpoint.status == WebhookEndpointStatusEnum.ACTIVE,
                    wants(event_type),
                    WebhookEvent.created_at >= WebhookEndpoint.created_at,
                    WebhookEvent.id.notin_(select(WebhookDelivery.event_id)),
                )
            )
        ).all()
        for event_id, workspace_id, endpoint_id in pairs:
            recorded = await db.execute(
                pg_insert(WebhookDelivery)
                .values(
                    status=WebhookDeliveryStatusEnum.PENDING,
                    next_attempt_at=utcnow(),
                    workspace_id=workspace_id,
                    event_id=event_id,
                    endpoint_id=endpoint_id,
                )
                .on_conflict_do_nothing(constraint="uq_webhook_deliveries_event_endpoint")
            )
            created += recorded.rowcount or 0
    await db.commit()
    return created


def _retry_at(attempts: int) -> datetime | None:
    if attempts >= MAX_ATTEMPTS:
        return None
    return utcnow() + timedelta(seconds=RETRY_DELAYS_SECONDS[attempts - 1])


async def _send_one(
    client: httpx2.AsyncClient,
    endpoint: WebhookEndpoint,
    secrets_for: list[str],
    event: WebhookEvent,
) -> tuple[bool, int | None, str | None]:
    body = orjson.dumps(envelope(event))
    headers = signature_headers(secrets_for, str(event.id), body, utcnow())
    try:
        async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
            response = await client.post(endpoint.url, content=body, headers=headers)
    except UnsafeUrlError as e:
        return False, None, f"unsafe url: {e}"[:500]
    except Exception as e:
        return False, None, f"{type(e).__name__}: {e}"[:500]
    if 200 <= response.status_code < 300:
        return True, response.status_code, None
    return False, response.status_code, f"HTTP {response.status_code}"


def delivery_transport() -> httpx2.AsyncBaseTransport:
    return SafeResolvingTransport()


async def deliver_due_webhooks(
    db: AsyncSession,
    transport: httpx2.AsyncBaseTransport,
    crypto: IntegrationCrypto | None = None,
) -> dict[str, int]:
    keys = crypto or get_default_crypto()
    now = utcnow()
    due = (
        (
            await lock_rows_skipping_locked(
                db,
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status == WebhookDeliveryStatusEnum.PENDING,
                    WebhookDelivery.next_attempt_at.isnot(None),
                    WebhookDelivery.next_attempt_at <= now,
                )
                .order_by(WebhookDelivery.next_attempt_at)
                .limit(DELIVERY_BATCH),
                of=WebhookDelivery,
            )
        )
        .scalars()
        .all()
    )
    stats = {"attempted": 0, "delivered": 0, "retrying": 0, "failed": 0, "cancelled": 0}
    if not due:
        return stats

    lease_until = utcnow() + DELIVERY_LEASE
    for delivery in due:
        delivery.next_attempt_at = lease_until
    await db.commit()

    events = {
        e.id: e
        for e in (await db.execute(select(WebhookEvent).where(WebhookEvent.id.in_([d.event_id for d in due]))))
        .scalars()
        .all()
    }
    endpoints = {
        e.id: e
        for e in (
            await db.execute(
                select(WebhookEndpoint).where(
                    WebhookEndpoint.id.in_([d.endpoint_id for d in due]),
                    WebhookEndpoint.status == WebhookEndpointStatusEnum.ACTIVE,
                )
            )
        )
        .scalars()
        .all()
    }

    per_endpoint: dict[UUID, list[WebhookDelivery]] = {}
    for delivery in due:
        if delivery.endpoint_id in endpoints and delivery.event_id in events:
            per_endpoint.setdefault(delivery.endpoint_id, []).append(delivery)
            continue
        delivery.status = WebhookDeliveryStatusEnum.FAILED
        delivery.next_attempt_at = None
        delivery.last_error = "endpoint is no longer active"
        stats["cancelled"] += 1
    await db.commit()

    gate = asyncio.Semaphore(SEND_CONCURRENCY)

    async def send_for_endpoint(
        client: httpx2.AsyncClient,
        endpoint: WebhookEndpoint,
        batch: list[WebhookDelivery],
    ) -> list[tuple[UUID, bool, int | None, str | None]]:
        try:
            secrets_for = signing_secrets(endpoint, keys)
        except Exception as e:
            return [(d.id, False, None, f"{type(e).__name__}: {e}"[:500]) for d in batch]
        results = []
        async with gate:
            for delivery in batch:
                ok, status_code, error = await _send_one(client, endpoint, secrets_for, events[delivery.event_id])
                results.append((delivery.id, ok, status_code, error))
        return results

    async with httpx2.AsyncClient(
        transport=transport,
        timeout=DELIVERY_TIMEOUT_SECONDS,
        follow_redirects=False,
    ) as client:
        outcomes = await asyncio.gather(
            *(send_for_endpoint(client, endpoints[eid], batch) for eid, batch in per_endpoint.items())
        )

    live = set(
        (await db.execute(select(WebhookDelivery.id).where(WebhookDelivery.id.in_([d.id for d in due]))))
        .scalars()
        .all()
    )
    by_delivery = {d.id: d for d in due if d.id in live}
    for delivery in due:
        if delivery.id not in live:
            db.expunge(delivery)
    for delivery_id, ok, status_code, error in (r for group in outcomes for r in group):
        delivery = by_delivery.get(delivery_id)
        if delivery is None:
            continue
        endpoint = endpoints[delivery.endpoint_id]
        delivery.attempts += 1
        stats["attempted"] += 1
        delivery.last_status_code = status_code
        delivery.last_error = error
        if ok:
            delivery.status = WebhookDeliveryStatusEnum.DELIVERED
            delivery.delivered_at = utcnow()
            delivery.next_attempt_at = None
            endpoint.consecutive_failures = 0
            stats["delivered"] += 1
            continue
        endpoint.consecutive_failures += 1
        retry_at = _retry_at(delivery.attempts)
        if retry_at is None:
            delivery.status = WebhookDeliveryStatusEnum.FAILED
            delivery.next_attempt_at = None
            stats["failed"] += 1
            logger.warning(f"Webhook delivery {delivery.id} gave up after {delivery.attempts} attempts: {error}")
        else:
            delivery.next_attempt_at = retry_at
            stats["retrying"] += 1
    await db.commit()
    return stats


class WebhookService:
    def __init__(self, db: AsyncSession, crypto: IntegrationCrypto | None = None) -> None:
        self.db = db
        self._crypto_override = crypto

    @property
    def crypto(self) -> IntegrationCrypto:
        return self._crypto_override or get_default_crypto()

    async def list_endpoints(self, workspace_id: UUID) -> list[WebhookEndpoint]:
        result = await self.db.execute(
            select(WebhookEndpoint)
            .where(WebhookEndpoint.workspace_id == workspace_id)
            .order_by(WebhookEndpoint.created_at.desc())
        )
        return list(result.scalars().all())

    async def create_endpoint(
        self,
        workspace_id: UUID,
        url: str,
        description: str | None,
        event_types: list[WebhookEventTypeEnum] | None,
    ) -> tuple[WebhookEndpoint, str] | None:
        await asyncio.to_thread(assert_safe_url, url)
        secret = new_secret()
        ciphertext, version = self.crypto.encrypt_string(secret)
        recorded = await self.db.execute(
            pg_insert(WebhookEndpoint)
            .values(
                url=url,
                description=description,
                event_types=[e.value for e in event_types] if event_types else None,
                encrypted_secret=ciphertext,
                encryption_key_version=version,
                status=WebhookEndpointStatusEnum.ACTIVE,
                workspace_id=workspace_id,
            )
            .on_conflict_do_nothing(constraint="uq_webhook_endpoints_workspace_url")
            .returning(WebhookEndpoint.id)
        )
        endpoint_id = recorded.scalar_one_or_none()
        if endpoint_id is None:
            await self.db.rollback()
            return None
        await self.db.commit()
        endpoint = await self.get_endpoint(workspace_id, endpoint_id)
        return endpoint, secret

    async def get_endpoint(self, workspace_id: UUID, endpoint_id: UUID) -> WebhookEndpoint | None:
        result = await self.db.execute(
            select(WebhookEndpoint).where(
                WebhookEndpoint.id == endpoint_id,
                WebhookEndpoint.workspace_id == workspace_id,
            )
        )
        return result.scalar_one_or_none()

    async def set_status(
        self,
        workspace_id: UUID,
        endpoint_id: UUID,
        status: WebhookEndpointStatusEnum,
    ) -> WebhookEndpoint | None:
        endpoint = await self.get_endpoint(workspace_id, endpoint_id)
        if endpoint is None:
            return None
        endpoint.status = status
        if status is WebhookEndpointStatusEnum.ACTIVE:
            endpoint.consecutive_failures = 0
        await self.db.commit()
        return endpoint

    async def set_event_types(
        self,
        workspace_id: UUID,
        endpoint_id: UUID,
        event_types: list[WebhookEventTypeEnum] | None,
    ) -> WebhookEndpoint | None:
        endpoint = await self.get_endpoint(workspace_id, endpoint_id)
        if endpoint is None:
            return None
        endpoint.event_types = [e.value for e in event_types] if event_types else None
        await self.db.commit()
        return endpoint

    async def rotate_secret(self, workspace_id: UUID, endpoint_id: UUID) -> tuple[WebhookEndpoint, str] | None:
        endpoint = await self.get_endpoint(workspace_id, endpoint_id)
        if endpoint is None:
            return None
        endpoint.encrypted_previous_secret = endpoint.encrypted_secret
        endpoint.previous_secret_expires_at = utcnow() + ROTATION_GRACE
        secret = new_secret()
        endpoint.encrypted_secret, endpoint.encryption_key_version = self.crypto.encrypt_string(secret)
        await self.db.commit()
        return endpoint, secret

    async def delete_endpoint(self, workspace_id: UUID, endpoint_id: UUID) -> bool:
        endpoint = await self.get_endpoint(workspace_id, endpoint_id)
        if endpoint is None:
            return False
        await self.db.delete(endpoint)
        await self.db.commit()
        return True

    async def list_deliveries(self, workspace_id: UUID, endpoint_id: UUID, limit: int) -> list[WebhookDelivery]:
        result = await self.db.execute(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.workspace_id == workspace_id,
                WebhookDelivery.endpoint_id == endpoint_id,
            )
            .order_by(WebhookDelivery.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())


async def get_webhook_service(db: AsyncSession = Depends(get_db)) -> WebhookService:
    return WebhookService(db)
