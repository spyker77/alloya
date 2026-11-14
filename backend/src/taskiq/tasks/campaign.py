import logging
from asyncio import get_running_loop, sleep
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from redis.exceptions import LockNotOwnedError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import CallStatusEnum
from src.infrastructure.db import db_context, lock_and_refresh, lock_row_keys, lock_rows_skipping_locked
from src.infrastructure.rate_limiter import RateLimitConfig
from src.infrastructure.redis import redis_context
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.do_not_call import DoNotCallNumber
from src.models.workspace import Workspace
from src.security.destination_filter import looks_like_bad_destination
from src.services.call import CallService
from src.services.campaign import CampaignService
from src.services.dial import enqueue_paced_call
from src.services.phone_number import PhoneNumberService
from src.services.webhook import kick_webhook_dispatch
from src.taskiq import broker
from src.taskiq.task_guard import report_failures
from src.utils.cron_utils import cron_matches_now
from src.utils.phone import normalize_to_e164
from src.utils.time_utils import current_business_time, is_within_calling_hours, utcnow

logger = logging.getLogger(__name__)

CAMPAIGN_PACER_INTERVAL_SECONDS = 10


@broker.task(schedule=[{"interval": CAMPAIGN_PACER_INTERVAL_SECONDS}])
async def process_campaign_pending_calls_task() -> dict[str, Any]:
    async with redis_context() as redis:
        deadline = get_running_loop().time() + CAMPAIGN_PACER_INTERVAL_SECONDS
        lock = redis.lock("campaign:dial-pacer", timeout=CAMPAIGN_PACER_INTERVAL_SECONDS, blocking=False)
        if not await lock.acquire():
            return {"queued": 0, "campaigns_checked": 0}
        try:
            return await _publish_pending_calls(deadline)
        finally:
            with suppress(LockNotOwnedError):
                await lock.release()


async def _publish_pending_calls(deadline: float) -> dict[str, Any]:
    loop = get_running_loop()
    batch_size = int(RateLimitConfig.LIVEKIT_CALLS_PER_SECOND)
    total_queued = 0
    checked = set()
    while True:
        async with db_context() as db:
            try:
                pending = select(Call.id).where(Call.campaign_id == Campaign.id, Call.status == CallStatusEnum.QUEUED)
                campaigns = (
                    await db.execute(
                        select(Campaign.id, Campaign.calling_hours).where(
                            Campaign.status == CampaignStatusEnum.RUNNING, pending.exists()
                        )
                    )
                ).all()
                checked.update(cid for cid, _ in campaigns)
                open_campaigns = [
                    cid for cid, hours in campaigns if not hours or is_within_calling_hours(hours, CONFIG.TIMEZONE)
                ]
                scheduled = Call.schedule_type == ScheduleTypeEnum.SCHEDULED
                standalone = select(Call.id).where(
                    Call.status == CallStatusEnum.QUEUED,
                    scheduled,
                    Call.campaign_id.is_(None),
                )
                priority = await lock_rows_skipping_locked(db, standalone.order_by(Call.scheduled_at, Call.id).limit(1))
                call_ids = list(priority.scalars())
                eligible_campaign = Call.campaign_id.in_(open_campaigns) | (
                    scheduled & (Campaign.status == CampaignStatusEnum.COMPLETED)
                )
                next_calls = (
                    select(Call.id)
                    .outerjoin(Campaign, Campaign.id == Call.campaign_id)
                    .where(
                        Call.status == CallStatusEnum.QUEUED,
                        eligible_campaign | (scheduled & Call.campaign_id.is_(None)),
                    )
                    .order_by(Call.created_at, Call.id)
                    .limit(batch_size - len(call_ids))
                )
                if call_ids:
                    next_calls = next_calls.where(Call.id != call_ids[0])
                call_ids.extend((await lock_rows_skipping_locked(db, next_calls, of=Call)).scalars())
                if loop.time() >= deadline:
                    break
                if call_ids:
                    await db.execute(update(Call).where(Call.id.in_(call_ids)).values(status=CallStatusEnum.PROCESSING))
                    await db.commit()
            except Exception as e:
                logger.exception("Error processing pending campaign calls")
                return {"status": "error", "message": str(e)}

        for cid in call_ids:
            if await enqueue_paced_call(cid):
                total_queued += 1

        if len(call_ids) < batch_size or loop.time() + 1 >= deadline:
            break
        await sleep(1)

    if total_queued:
        logger.info(f"Queued {total_queued} pending campaign calls")

    return {"queued": total_queued, "campaigns_checked": len(checked)}


async def _lock_campaign(db: AsyncSession, campaign_id: UUID) -> tuple[Campaign, CurrencyEnum] | None:
    currency = (
        await lock_row_keys(
            db,
            select(Workspace.billing_currency).where(
                Workspace.id == select(Campaign.workspace_id).where(Campaign.id == campaign_id).scalar_subquery()
            ),
        )
    ).scalar_one_or_none()
    if currency is None:
        return None
    campaign = (await lock_and_refresh(db, select(Campaign).where(Campaign.id == campaign_id))).scalar_one_or_none()
    return (campaign, currency) if campaign is not None else None


async def _populate_campaign(
    db: AsyncSession,
    campaign: Campaign,
    currency: CurrencyEnum,
    since: datetime | None,
    pause_without_number: bool,
) -> dict[str, Any]:
    if not campaign.call_list:
        return {"status": "error", "message": "Нет списка контактов"}
    if not await CampaignService(db).attestation_covers(campaign):
        return {"status": "skipped", "message": "Список контактов не подтверждён"}
    config = await CallService(db).load_assistant_config(campaign.assistant_id, campaign.workspace_id)
    if not config:
        return {"status": "error", "message": "Ассистент не найден"}
    phone, _ = await PhoneNumberService(db).get_available_phone_for_workspace(campaign.workspace_id)
    if not phone:
        if pause_without_number:
            campaign.status = CampaignStatusEnum.PAUSED
            campaign.paused_at = utcnow()
            campaign.paused_reason = "Нет доступных номеров"
            await db.commit()
            await kick_webhook_dispatch()
        return {"status": "error", "message": "Нет доступных номеров"}

    contacts = {}
    for contact in campaign.call_list:
        number = normalize_to_e164(contact.get("phone") or "")
        if number and not looks_like_bad_destination(number):
            contacts.setdefault(number, contact)
    if contacts:
        existing = select(Call.called_number).where(Call.campaign_id == campaign.id, Call.called_number.in_(contacts))
        if since is not None:
            existing = existing.where(Call.created_at >= since)
        suppressed = select(DoNotCallNumber.phone).where(
            DoNotCallNumber.workspace_id == campaign.workspace_id,
            DoNotCallNumber.phone.in_(contacts),
        )
        for number in await db.scalars(existing.union(suppressed)):
            contacts.pop(number, None)

    assistant_config = config.model_dump(mode="json")
    scheduled_at = campaign.scheduled_at if campaign.schedule_type == ScheduleTypeEnum.SCHEDULED else None
    db.add_all(
        CallService.build_outbound_call(
            called_number=number,
            outgoing_number=phone.phone_number,
            assistant_id=campaign.assistant_id,
            team_id=config.team_id,
            assistant_config=assistant_config,
            workspace_id=campaign.workspace_id,
            currency=currency,
            phone_number_id=phone.id,
            scheduled_at=scheduled_at,
            schedule_type=campaign.schedule_type,
            campaign_id=campaign.id,
            call_variables=contact.get("variables", {}),
        )
        for number, contact in contacts.items()
    )
    await db.commit()
    return {"status": "success", "calls_created": len(contacts)}


@broker.task(schedule=[{"cron": "* * * * *"}])
@report_failures
async def process_recurring_campaigns_task() -> dict[str, Any]:
    now = current_business_time()
    minute_start = now.astimezone(UTC).replace(second=0, microsecond=0)
    async with db_context() as db:
        campaigns = (
            await db.execute(
                select(Campaign.id, Campaign.cron_expression).where(
                    Campaign.status == CampaignStatusEnum.RUNNING,
                    Campaign.schedule_type == ScheduleTypeEnum.RECURRING,
                    Campaign.cron_expression.is_not(None),
                )
            )
        ).all()
    if not campaigns:
        return {"processed": 0, "reason": "no_recurring_campaigns"}

    campaigns_triggered = 0
    total_queued = 0
    for campaign_id, expression in campaigns:
        if not cron_matches_now(expression, now):
            continue
        async with db_context() as db:
            locked = await _lock_campaign(db, campaign_id)
            if locked is None:
                continue
            campaign, currency = locked
            if (
                campaign.status != CampaignStatusEnum.RUNNING
                or campaign.schedule_type != ScheduleTypeEnum.RECURRING
                or not cron_matches_now(campaign.cron_expression, now)
                or (campaign.calling_hours and not is_within_calling_hours(campaign.calling_hours, CONFIG.TIMEZONE))
            ):
                continue
            result = await _populate_campaign(db, campaign, currency, minute_start, pause_without_number=False)
            if result["status"] == "success":
                campaigns_triggered += 1
                total_queued += result["calls_created"]
    return {"queued": total_queued, "campaigns_triggered": campaigns_triggered, "campaigns_checked": len(campaigns)}


@broker.task(schedule=[{"interval": 10}])
async def process_scheduled_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            now = utcnow()
            campaigns_activated = (
                await db.execute(
                    update(Campaign)
                    .where(Campaign.status == CampaignStatusEnum.SCHEDULED, Campaign.scheduled_at <= now)
                    .values(status=CampaignStatusEnum.RUNNING)
                )
            ).rowcount
            calls_activated = (
                await db.execute(
                    update(Call)
                    .where(
                        Call.status == CallStatusEnum.SCHEDULED,
                        Call.schedule_type == ScheduleTypeEnum.SCHEDULED,
                        Call.scheduled_at <= now,
                    )
                    .values(status=CallStatusEnum.QUEUED)
                )
            ).rowcount
            await db.commit()
        except Exception as e:
            logger.exception("Error activating scheduled calls")
            return {"status": "error", "message": str(e)}

    return {"campaigns_activated": campaigns_activated, "calls_activated": calls_activated}


@broker.task
@report_failures
async def process_campaign_calls_task(campaign_id: str) -> dict[str, Any]:
    async with db_context() as db:
        locked = await _lock_campaign(db, UUID(campaign_id))
        if locked is None:
            return {"status": "error", "message": "Кампания не найдена"}
        campaign, currency = locked
        if campaign.status not in (CampaignStatusEnum.RUNNING, CampaignStatusEnum.SCHEDULED):
            return {"status": "skipped", "message": f"Campaign status is {campaign.status}"}
        return await _populate_campaign(db, campaign, currency, campaign.started_at, pause_without_number=True)


@broker.task(schedule=[{"cron": "*/5 * * * *"}])
async def check_campaign_completion_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            result = await db.execute(select(Campaign).where(Campaign.status == CampaignStatusEnum.RUNNING))
            campaigns = list(result.scalars().all())

            if not campaigns:
                return {"checked": 0, "completed": 0}

            service = CampaignService(db)
            completed = 0

            for campaign in campaigns:
                if await service.check_and_complete_campaign(campaign.id):
                    completed += 1

            if completed > 0:
                logger.info(f"Marked {completed} campaigns as completed")

            return {"checked": len(campaigns), "completed": completed}

        except Exception as e:
            logger.exception("Error checking campaign completion")
            return {"status": "error", "message": str(e)}
