import logging
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.orm import joinedload

from src.config import CONFIG
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import CallStatusEnum
from src.infrastructure.db import db_context, lock_rows_skipping_locked
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.workspace import Workspace
from src.security.destination_filter import looks_like_bad_destination
from src.services.call import CallService
from src.services.campaign import CampaignService
from src.services.dial import enqueue_paced_call
from src.services.phone_number import PhoneNumberService
from src.services.webhook import kick_webhook_dispatch
from src.taskiq import broker
from src.utils.cron_utils import cron_matches_now
from src.utils.time_utils import current_business_time, is_within_calling_hours, utcnow

logger = logging.getLogger(__name__)


@broker.task(schedule=[{"interval": 10}])  # polling cadence only — the global token bucket paces actual dialing
async def process_campaign_pending_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            call_ids_to_queue: list[UUID] = []

            result = await db.execute(
                select(Campaign)
                .join(Call, Campaign.id == Call.campaign_id)
                .where(
                    Campaign.status == CampaignStatusEnum.RUNNING,
                    Call.status == CallStatusEnum.QUEUED,
                )
                .distinct()
                .limit(10)
            )
            campaigns = list(result.scalars().all())
            for campaign in campaigns:
                if campaign.calling_hours and not is_within_calling_hours(campaign.calling_hours, CONFIG.TIMEZONE):
                    continue
                # Lock the rows so a concurrent promoter (the campaign-start task, or a slow tick overlapping
                # the next) can't grab the same QUEUED calls and dial them twice; SKIP LOCKED keeps it non-blocking.
                calls_result = await lock_rows_skipping_locked(
                    db, select(Call.id).where(Call.campaign_id == campaign.id, Call.status == CallStatusEnum.QUEUED)
                )
                selected_ids = list(calls_result.scalars().all())

                if selected_ids:
                    # Flip to PROCESSING before enqueuing so the concurrent promoter above can't re-pick them.
                    await db.execute(
                        update(Call).where(Call.id.in_(selected_ids)).values(status=CallStatusEnum.PROCESSING)
                    )
                    call_ids_to_queue.extend(selected_ids)

            # Appointment flow: explicitly scheduled calls (callbacks, single scheduled dials, auto-retries)
            # dial at their time regardless of campaign membership or calling hours. Campaign-flow picks above
            # are already PROCESSING in this transaction, so the QUEUED filter can't double-select them.
            # PAUSED campaigns hold theirs until resume (the worker would just requeue them each tick).
            scheduled_result = await lock_rows_skipping_locked(
                db,
                select(Call.id)
                .outerjoin(Campaign, Campaign.id == Call.campaign_id)
                .where(
                    Call.status == CallStatusEnum.QUEUED,
                    Call.schedule_type == ScheduleTypeEnum.SCHEDULED,
                    or_(Call.campaign_id.is_(None), Campaign.status != CampaignStatusEnum.PAUSED),
                ),
                of=Call,
            )
            scheduled_ids = list(scheduled_result.scalars().all())
            if scheduled_ids:
                await db.execute(
                    update(Call).where(Call.id.in_(scheduled_ids)).values(status=CallStatusEnum.PROCESSING)
                )
                call_ids_to_queue.extend(scheduled_ids)

            campaign_count = len(campaigns)
            await db.commit()

        except Exception as e:
            logger.exception("Error processing pending campaign calls")
            return {"status": "error", "message": str(e)}

    # Enqueue outside the DB transaction.
    total_queued = 0
    for cid in call_ids_to_queue:
        if await enqueue_paced_call(cid):
            total_queued += 1

    if total_queued > 0:
        logger.info(f"Queued {total_queued} pending campaign calls")

    return {"queued": total_queued, "campaigns_checked": campaign_count}


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def process_recurring_campaigns_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            now = utcnow()

            result = await db.execute(
                select(Campaign)
                .options(joinedload(Campaign.assistant))
                .where(
                    Campaign.status == CampaignStatusEnum.RUNNING,
                    Campaign.schedule_type == ScheduleTypeEnum.RECURRING,
                    Campaign.cron_expression.isnot(None),
                )
            )
            campaigns = list(result.unique().scalars().all())

            if not campaigns:
                return {"processed": 0, "reason": "no_recurring_campaigns"}

            campaigns_triggered = 0
            total_queued = 0

            for campaign in campaigns:
                if not cron_matches_now(campaign.cron_expression, current_business_time()):  # recurring cron is LOCAL
                    continue

                if campaign.calling_hours and not is_within_calling_hours(campaign.calling_hours, CONFIG.TIMEZONE):
                    continue

                if not campaign.call_list or not campaign.assistant:
                    continue

                if not await CampaignService(db).attestation_covers(campaign):
                    logger.warning(f"Campaign {campaign.id}: base changed since attestation, skipping this tick")
                    continue

                campaigns_triggered += 1

                assistant = campaign.assistant
                config = await CallService(db).load_assistant_config(assistant.id, campaign.workspace_id)
                if not config:
                    logger.warning(f"Campaign {campaign.id}: assistant {assistant.id} not loadable, skipping")
                    continue
                assistant_config = config.model_dump(mode="json")

                phone_service = PhoneNumberService(db)
                phone_record, _ = await phone_service.get_available_phone_for_workspace(campaign.workspace_id)

                if not phone_record:
                    logger.error(f"No available phone for recurring campaign {campaign.id}")
                    continue

                workspace = await db.get(Workspace, campaign.workspace_id)
                if not workspace:
                    logger.error(f"Workspace {campaign.workspace_id} not found for campaign {campaign.id}")
                    continue

                billing_currency = workspace.billing_currency

                minute_start = now.replace(second=0, microsecond=0)
                existing_result = await db.execute(
                    select(Call.called_number).where(
                        Call.campaign_id == campaign.id,
                        Call.created_at >= minute_start,
                    )
                )
                already_created = set(existing_result.scalars().all())

                for contact in campaign.call_list:
                    phone_number = contact.get("phone")
                    if not phone_number or phone_number in already_created:
                        continue
                    if looks_like_bad_destination(phone_number):
                        logger.warning(f"Campaign {campaign.id}: skipping blocked destination {phone_number}")
                        continue

                    call = CallService.build_outbound_call(
                        called_number=phone_number,
                        outgoing_number=phone_record.phone_number,
                        assistant_id=campaign.assistant_id,
                        team_id=config.team_id,
                        assistant_config=assistant_config,
                        workspace_id=campaign.workspace_id,
                        currency=billing_currency,
                        phone_number_id=phone_record.id,
                        schedule_type=ScheduleTypeEnum.RECURRING,
                        campaign_id=campaign.id,
                        call_variables=contact.get("variables", {}),
                    )
                    db.add(call)
                    total_queued += 1
                    # Backstop for campaigns stored before schema-level dedup: never dial one person twice.
                    already_created.add(phone_number)

            await db.commit()  # calls land QUEUED; the pending-calls pacer promotes + paces them

        except Exception as e:
            logger.exception("Error processing recurring campaigns")
            return {"status": "error", "message": str(e)}

    if total_queued > 0:
        logger.info(f"RECURRING: queued {total_queued} calls from {campaigns_triggered} campaigns")

    return {"queued": total_queued, "campaigns_triggered": campaigns_triggered, "campaigns_checked": len(campaigns)}


@broker.task(schedule=[{"interval": 10}])  # every 10 seconds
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
async def process_campaign_calls_task(campaign_id: str) -> dict[str, Any]:
    camp_id = UUID(campaign_id)
    logger.info(f"Processing campaign {camp_id}")

    calls_created = 0

    async with db_context() as db:
        try:
            result = await db.execute(
                select(Campaign).options(joinedload(Campaign.assistant)).where(Campaign.id == camp_id)
            )
            campaign = result.unique().scalar_one_or_none()

            if not campaign:
                logger.error(f"Campaign {camp_id} not found")
                return {"status": "error", "message": "Кампания не найдена"}

            if campaign.status not in (CampaignStatusEnum.RUNNING, CampaignStatusEnum.SCHEDULED):
                logger.info(f"Campaign {camp_id} is not active (status={campaign.status})")
                return {"status": "skipped", "message": f"Campaign status is {campaign.status}"}

            if not campaign.call_list:
                logger.warning(f"Campaign {camp_id} has no call list")
                return {"status": "error", "message": "Нет списка контактов"}

            assistant = campaign.assistant
            config = await CallService(db).load_assistant_config(assistant.id, campaign.workspace_id)
            if not config:
                logger.error(f"Campaign {camp_id}: assistant {assistant.id} not loadable")
                return {"status": "error", "message": "Ассистент не найден"}
            assistant_config = config.model_dump(mode="json")

            phone_service = PhoneNumberService(db)
            phone_record, _ = await phone_service.get_available_phone_for_workspace(campaign.workspace_id)

            if not phone_record:
                logger.error(f"No available phone for campaign {camp_id}")
                campaign.status = CampaignStatusEnum.PAUSED
                campaign.paused_at = utcnow()
                campaign.paused_reason = "Нет доступных номеров"
                await db.commit()
                await kick_webhook_dispatch()
                return {"status": "error", "message": "Нет доступных номеров"}

            billing_currency = (await db.get_one(Workspace, campaign.workspace_id)).billing_currency

            dedup_query = select(Call.called_number).where(Call.campaign_id == campaign.id)
            if campaign.started_at:
                dedup_query = dedup_query.where(Call.created_at >= campaign.started_at)
            already_called = set((await db.execute(dedup_query)).scalars())

            calls_created = 0
            for contact in campaign.call_list:
                phone_number = contact.get("phone")
                if not phone_number:
                    continue
                if looks_like_bad_destination(phone_number):
                    logger.warning(f"Campaign {campaign.id}: skipping blocked destination {phone_number}")
                    continue
                if phone_number in already_called:
                    continue

                # Scheduled campaigns set scheduled_at so process_scheduled_calls_task fires them later.
                scheduled_at = campaign.scheduled_at if campaign.schedule_type == ScheduleTypeEnum.SCHEDULED else None
                call = CallService.build_outbound_call(
                    called_number=phone_number,
                    outgoing_number=phone_record.phone_number,
                    assistant_id=campaign.assistant_id,
                    team_id=config.team_id,
                    assistant_config=assistant_config,
                    workspace_id=campaign.workspace_id,
                    currency=billing_currency,
                    phone_number_id=phone_record.id,
                    scheduled_at=scheduled_at,
                    schedule_type=campaign.schedule_type,
                    campaign_id=campaign.id,
                    call_variables=contact.get("variables", {}),
                )
                db.add(call)
                calls_created += 1
                # Backstop for campaigns stored before schema-level dedup: never dial one person twice.
                already_called.add(phone_number)

            await db.commit()  # calls land QUEUED (or SCHEDULED); the pacer + activation task dial them

        except Exception as e:
            logger.exception(f"Error processing campaign {camp_id}")
            return {"status": "error", "message": str(e)}

    logger.info(f"Campaign {camp_id}: created {calls_created} calls")
    return {"status": "success", "calls_created": calls_created}


@broker.task(schedule=[{"cron": "*/5 * * * *"}])  # every 5 minutes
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
