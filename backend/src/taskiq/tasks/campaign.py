import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import joinedload

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.common import TaskSkipReasonEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.infrastructure.db import db_context
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.workspace import Workspace
from src.schemas.call import AssistantConfig
from src.services.campaign import CampaignService
from src.services.phone_number import PhoneNumberService
from src.taskiq import broker
from src.utils.time_utils import is_within_calling_hours, utcnow

logger = logging.getLogger(__name__)


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def process_campaign_pending_calls_task() -> dict[str, Any]:
    async with db_context() as db:
        try:
            result = await db.execute(
                select(Campaign)
                .join(Call, Campaign.id == Call.campaign_id)
                .where(
                    Campaign.status == CampaignStatusEnum.RUNNING,
                    Campaign.schedule_type == ScheduleTypeEnum.IMMEDIATE,
                    Call.status == CallStatusEnum.QUEUED,
                )
                .distinct()
                .limit(10)
            )
            campaigns = list(result.scalars().all())

            if not campaigns:
                return {"processed": 0}

            call_ids_to_queue: list[UUID] = []
            for campaign in campaigns:
                if campaign.calling_hours and not is_within_calling_hours(campaign.calling_hours):
                    continue

                # SKIP LOCKED prevents contention with other scheduler replicas:
                # if another replica already locked these rows, skip them.
                calls_result = await db.execute(
                    select(Call.id)
                    .where(Call.campaign_id == campaign.id, Call.status == CallStatusEnum.QUEUED)
                    .with_for_update(skip_locked=True)
                )
                selected_ids = list(calls_result.scalars().all())

                if selected_ids:
                    # Transition QUEUED → PROCESSING before enqueuing to prevent
                    # another scheduler replica from picking up the same calls.
                    await db.execute(
                        update(Call).where(Call.id.in_(selected_ids)).values(status=CallStatusEnum.PROCESSING)
                    )
                    call_ids_to_queue.extend(selected_ids)

            campaign_count = len(campaigns)
            await db.commit()

        except Exception as e:
            logger.exception("Error processing pending campaign calls")
            return {"status": "error", "message": str(e)}

    # Enqueue outside the DB transaction.
    from src.taskiq.tasks.call import process_call_task

    total_queued = 0
    for cid in call_ids_to_queue:
        try:
            await process_call_task.kiq(str(cid))
            total_queued += 1
        except Exception:
            logger.exception(f"Failed to queue campaign call {cid}")

    if total_queued > 0:
        logger.info(f"Queued {total_queued} pending campaign calls")

    return {"queued": total_queued, "campaigns_checked": campaign_count}


@broker.task(schedule=[{"cron": "* * * * *"}])  # every minute
async def process_recurring_campaigns_task() -> dict[str, Any]:
    from src.utils.cron_utils import cron_matches_now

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

            total_queued = 0
            campaigns_triggered = 0
            all_new_call_ids: list[UUID] = []

            for campaign in campaigns:
                if not cron_matches_now(campaign.cron_expression, now):
                    continue

                if campaign.calling_hours and not is_within_calling_hours(campaign.calling_hours):
                    logger.debug(f"Campaign {campaign.id} cron matched but outside calling hours")
                    continue

                if not campaign.call_list or not campaign.assistant:
                    continue

                campaigns_triggered += 1

                assistant = campaign.assistant
                assistant_config = AssistantConfig(
                    workspace_id=campaign.workspace_id,
                    name=assistant.name,
                    system_prompt=assistant.system_prompt,
                    language=assistant.language,
                    tools=assistant.tools,
                    voice=assistant.voice,
                    llm_model=assistant.llm_model,
                    temperature=assistant.temperature,
                    enabled_builtin_tools=assistant.enabled_builtin_tools,
                    first_message_mode=assistant.first_message_mode,
                    first_message=assistant.first_message,
                    max_duration_seconds=assistant.max_duration_seconds,
                    voicemail_detection=assistant.voicemail_detection,
                    voicemail_action=assistant.voicemail_action,
                    voicemail_message=assistant.voicemail_message,
                    role_type=assistant.role_type,
                    transcript_email_recipients=assistant.transcript_email_recipients,
                    forward_phone_number=assistant.forward_phone_number,
                    auto_retry_enabled=assistant.auto_retry_enabled,
                    auto_retry_max_attempts=assistant.auto_retry_max_attempts,
                    auto_retry_delay_minutes=assistant.auto_retry_delay_minutes,
                    enabled_integration_connection_ids=assistant.enabled_integration_connection_ids,
                ).model_dump(mode="json")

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

                # Dedup: batch-check which contacts already have calls in this
                # cron minute.  Prevents duplicate calls if the task fires twice
                # due to scheduler overlap during k8s deployment.
                minute_start = now.replace(second=0, microsecond=0)
                existing_result = await db.execute(
                    select(Call.called_number).where(
                        Call.campaign_id == campaign.id,
                        Call.created_at >= minute_start,
                    )
                )
                already_created = set(existing_result.scalars().all())

                new_call_ids: list[UUID] = []
                for contact in campaign.call_list:
                    phone_number = contact.get("phone")
                    if not phone_number or phone_number in already_created:
                        continue

                    call = Call(
                        direction=CallDirectionEnum.OUTGOING,
                        called_number=phone_number,
                        outgoing_number=phone_record.phone_number,
                        workspace_id=campaign.workspace_id,
                        assistant_id=campaign.assistant_id,
                        assistant_config=assistant_config,
                        campaign_id=campaign.id,
                        call_variables=contact.get("variables", {}),
                        schedule_type=ScheduleTypeEnum.RECURRING,
                        status=CallStatusEnum.QUEUED,
                        currency=billing_currency,
                    )
                    db.add(call)
                    new_call_ids.append(call.id)

                await db.flush()
                all_new_call_ids.extend(new_call_ids)

            await db.commit()

        except Exception as e:
            logger.exception("Error processing recurring campaigns")
            return {"status": "error", "message": str(e)}

    from src.taskiq.tasks.call import process_call_task

    for call_id in all_new_call_ids:
        try:
            await process_call_task.kiq(str(call_id))
            total_queued += 1
        except Exception:
            logger.exception(f"Failed to queue recurring campaign call {call_id}")

    if total_queued > 0:
        logger.info(
            f"RECURRING: Queued {total_queued} calls from {campaigns_triggered} campaigns "
            f"(checked {len(campaigns)} total)"
        )

    return {"queued": total_queued, "campaigns_triggered": campaigns_triggered, "campaigns_checked": len(campaigns)}


@broker.task(schedule=[{"interval": 10}])  # every 10 seconds
async def process_scheduled_calls_task() -> dict[str, Any]:
    call_ids_to_queue: list[UUID] = []
    campaigns_activated = 0

    async with db_context() as db:
        try:
            now = utcnow()

            scheduled_campaigns = await db.execute(
                select(Campaign).where(
                    Campaign.status == CampaignStatusEnum.SCHEDULED,
                    Campaign.scheduled_at <= now,
                )
            )
            for campaign in scheduled_campaigns.scalars().all():
                campaign.status = CampaignStatusEnum.RUNNING
                campaigns_activated += 1
                logger.info(f"Campaign {campaign.id} transitioned SCHEDULED -> RUNNING")

            # SKIP LOCKED prevents contention with other scheduler replicas.
            result = await db.execute(
                select(Call.id)
                .where(
                    Call.status == CallStatusEnum.SCHEDULED,
                    Call.schedule_type == ScheduleTypeEnum.SCHEDULED,
                    Call.scheduled_at <= now,
                )
                .limit(50)
                .with_for_update(skip_locked=True)
            )
            call_ids_to_queue = list(result.scalars().all())

            # Mark as PROCESSING before enqueuing to prevent double-pickup.
            if call_ids_to_queue:
                await db.execute(
                    update(Call).where(Call.id.in_(call_ids_to_queue)).values(status=CallStatusEnum.PROCESSING)
                )
                logger.info(f"Found {len(call_ids_to_queue)} scheduled calls ready for processing")

            await db.commit()

        except Exception as e:
            logger.exception("Error processing scheduled calls")
            return {"status": "error", "message": str(e)}

    if not call_ids_to_queue:
        return {"processed": 0, "campaigns_activated": campaigns_activated}

    from src.taskiq.tasks.call import process_call_task

    processed = 0
    for cid in call_ids_to_queue:
        try:
            await process_call_task.kiq(str(cid))
            processed += 1
        except Exception:
            logger.exception(f"Failed to queue scheduled call {cid}")

    return {"processed": processed, "total_found": len(call_ids_to_queue), "campaigns_activated": campaigns_activated}


@broker.task
async def process_campaign_calls_task(campaign_id: str) -> dict[str, Any]:
    camp_id = UUID(campaign_id)
    logger.info(f"Processing campaign {camp_id}")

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
            assistant_config = AssistantConfig(
                workspace_id=campaign.workspace_id,
                name=assistant.name,
                system_prompt=assistant.system_prompt,
                language=assistant.language,
                tools=assistant.tools,
                voice=assistant.voice,
                llm_model=assistant.llm_model,
                temperature=assistant.temperature,
                enabled_builtin_tools=assistant.enabled_builtin_tools,
                first_message_mode=assistant.first_message_mode,
                first_message=assistant.first_message,
                max_duration_seconds=assistant.max_duration_seconds,
                voicemail_detection=assistant.voicemail_detection,
                voicemail_action=assistant.voicemail_action,
                voicemail_message=assistant.voicemail_message,
                role_type=assistant.role_type,
                transcript_email_recipients=assistant.transcript_email_recipients,
                forward_phone_number=assistant.forward_phone_number,
                enabled_integration_connection_ids=assistant.enabled_integration_connection_ids,
            ).model_dump(mode="json")

            phone_service = PhoneNumberService(db)
            phone_record, _ = await phone_service.get_available_phone_for_workspace(campaign.workspace_id)

            if not phone_record:
                logger.error(f"No available phone for campaign {camp_id}")
                campaign.status = CampaignStatusEnum.PAUSED
                await db.commit()
                return {"status": "error", "message": "Нет доступных номеров"}

            billing_currency = (await db.get_one(Workspace, campaign.workspace_id)).billing_currency

            calls_created = 0
            for contact in campaign.call_list:
                phone_number = contact.get("phone")
                if not phone_number:
                    continue

                dedup_query = select(Call).where(
                    Call.campaign_id == campaign.id,
                    Call.called_number == phone_number,
                    Call.retry_count == 0,
                )
                if campaign.started_at:
                    dedup_query = dedup_query.where(Call.created_at >= campaign.started_at)
                existing = await db.execute(dedup_query)
                if existing.scalar_one_or_none():
                    continue

                # Scheduled campaigns use SCHEDULED so process_scheduled_calls_task picks them up.
                call_status = (
                    CallStatusEnum.SCHEDULED
                    if campaign.schedule_type == ScheduleTypeEnum.SCHEDULED and campaign.scheduled_at
                    else CallStatusEnum.QUEUED
                )
                call = Call(
                    direction=CallDirectionEnum.OUTGOING,
                    called_number=phone_number,
                    outgoing_number=phone_record.phone_number,
                    workspace_id=campaign.workspace_id,
                    assistant_id=campaign.assistant_id,
                    assistant_config=assistant_config,
                    campaign_id=campaign.id,
                    call_variables=contact.get("variables", {}),
                    schedule_type=campaign.schedule_type,
                    scheduled_at=campaign.scheduled_at,
                    status=call_status,
                    currency=billing_currency,
                )
                db.add(call)
                calls_created += 1

            await db.commit()

            if campaign.schedule_type == ScheduleTypeEnum.IMMEDIATE:
                if campaign.calling_hours and not is_within_calling_hours(campaign.calling_hours):
                    logger.info(f"Campaign {camp_id}: outside calling hours, calls will be processed later")
                    return {
                        "status": "success",
                        "calls_created": calls_created,
                        "queued": 0,
                        "reason": TaskSkipReasonEnum.OUTSIDE_CALLING_HOURS,
                    }

                result = await db.execute(
                    select(Call).where(Call.campaign_id == campaign.id, Call.status == CallStatusEnum.QUEUED)
                )
                calls_to_queue = list(result.scalars().all())

                from src.taskiq.tasks.call import process_call_task

                queued = 0
                for call in calls_to_queue:
                    await process_call_task.kiq(str(call.id))
                    queued += 1

                logger.info(f"Campaign {camp_id}: created {calls_created} calls, queued {queued}")
                return {"status": "success", "calls_created": calls_created, "queued": queued}

            logger.info(f"Campaign {camp_id}: created {calls_created} calls (scheduled)")
            return {"status": "success", "calls_created": calls_created}

        except Exception as e:
            logger.exception(f"Error processing campaign {camp_id}")
            return {"status": "error", "message": str(e)}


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
