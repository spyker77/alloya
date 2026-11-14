import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select, update

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import (
    DEFAULT_TELEPHONY_PROVIDER,
    CallStatusEnum,
    EndCallReasonEnum,
)
from src.handlers.call_helpers.telephony.livekit_control import DialAcknowledgementLost, LiveKitControlClient
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_room_name
from src.infrastructure.db import db_context, lock_and_refresh
from src.infrastructure.rate_limiter import RateLimitConfig, RateLimiter
from src.models.call import Call
from src.models.campaign import Campaign
from src.services.billing import can_workspace_make_calls
from src.services.call import CALL_SETUP_FAILED
from src.services.call_session import CallSessionService
from src.services.call_state import claim_call_for_dialing
from src.taskiq import broker
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

TOKEN_WAIT_SECONDS = 30.0


@broker.task(retry_on_error=True, max_retries=3)
async def process_call_task(call_id: str) -> dict[str, Any]:
    job_id = UUID(call_id)
    logger.info(f"Processing call task {job_id}")

    async with db_context() as db:
        result = await lock_and_refresh(db, select(Call).where(Call.id == job_id))
        call = result.scalar_one_or_none()

        if not call:
            logger.error(f"Call {job_id} not found in database")
            return {"status": CallStatusEnum.ERROR, "message": "Звонок не найден"}

        if (
            call.status not in (CallStatusEnum.PROCESSING, CallStatusEnum.QUEUED)
            or call.dial_claimed_at
            or call.call_sid
            or call.started_at
        ):
            return {"status": call.status, "call_sid": call.call_sid}

        campaign_id = call.campaign_id
        if campaign_id is not None:
            campaign_status = (
                await db.execute(select(Campaign.status).where(Campaign.id == call.campaign_id))
            ).scalar_one_or_none()
            if campaign_status == CampaignStatusEnum.STOPPED:
                call.status = CallStatusEnum.CANCELLED
                await db.commit()
                logger.info(f"Call {job_id} cancelled — campaign {call.campaign_id} stopped")
                return {"status": CallStatusEnum.CANCELLED, "message": "Кампания остановлена"}
            if campaign_status == CampaignStatusEnum.PAUSED:
                call.status = CallStatusEnum.QUEUED
                await db.commit()
                logger.info(f"Call {job_id} requeued — campaign {call.campaign_id} paused")
                return {"status": CallStatusEnum.QUEUED, "message": "Кампания приостановлена"}

        outgoing_number = call.outgoing_number
        workspace_id = call.workspace_id

        if not await claim_call_for_dialing(db, job_id):
            await db.refresh(call)
            return {"status": call.status, "call_sid": call.call_sid}

    async with db_context() as db:
        allowed, billing_reason = await can_workspace_make_calls(db, workspace_id)
        if not allowed:
            blocked = (await lock_and_refresh(db, select(Call).where(Call.id == job_id))).scalar_one_or_none()
            if blocked is None:
                return {"status": CallStatusEnum.ERROR, "message": "Звонок не найден"}
            if blocked.status != CallStatusEnum.PROCESSING or blocked.dial_claimed_at or blocked.call_sid:
                return {"status": blocked.status, "call_sid": blocked.call_sid}
            blocked.status = CallStatusEnum.CANCELLED
            blocked.error = billing_reason
            await CallSessionService(db).end_session(job_id)
            await db.commit()
            return {"status": CallStatusEnum.CANCELLED, "message": billing_reason}

    rl_key, rl_rate, rl_capacity = RateLimitConfig.get_telephony_rate_limit(DEFAULT_TELEPHONY_PROVIDER)
    try:
        await RateLimiter.wait_for_token(
            key=rl_key,
            rate=rl_rate,
            capacity=rl_capacity,
            timeout=TOKEN_WAIT_SECONDS,
            reserved_tokens=1 if campaign_id is not None else 0,
        )
    except TimeoutError:
        return await _requeue_rate_limited(job_id)

    async with db_context() as db:
        route = await CallSessionService(db).claim_outbound_dial(job_id, workspace_id, campaign_id, outgoing_number)
        if route is None:
            return {"status": await db.scalar(select(Call.status).where(Call.id == job_id))}

    try:
        call_sid = await _initiate_livekit_call(job_id, route.called_number, route.outgoing_number, route.trunk_id)
    except DialAcknowledgementLost:
        logger.warning(f"No origination acknowledgement for {job_id}; awaiting carrier or session cleanup")
        async with db_context() as db:
            return {"status": await db.scalar(select(Call.status).where(Call.id == job_id))}

    except Exception as e:
        logger.exception(f"Error processing call {job_id}")

        try:
            async with db_context() as db:
                call = (await lock_and_refresh(db, select(Call).where(Call.id == job_id))).scalar_one_or_none()
                if call and call.status == CallStatusEnum.PROCESSING and call.started_at is None and not call.call_sid:
                    call.status = CallStatusEnum.ERROR
                    call.error = CALL_SETUP_FAILED
                    call.ended_at = utcnow()
                    await CallSessionService(db).end_session(job_id, EndCallReasonEnum.ERROR, failed=True)
                    await db.commit()
                if call:
                    return {"status": call.status, "message": call.error}
        except Exception:
            logger.exception("Failed to update call status")

        return {"status": CallStatusEnum.ERROR, "message": str(e)}

    async with db_context() as db:
        await db.execute(update(Call).where(Call.id == job_id, Call.call_sid.is_(None)).values(call_sid=call_sid))
        await db.commit()
        return {"status": await db.scalar(select(Call.status).where(Call.id == job_id)), "call_sid": call_sid}


async def _requeue_rate_limited(job_id: UUID) -> dict[str, Any]:
    async with db_context() as db:
        call = (await lock_and_refresh(db, select(Call).where(Call.id == job_id))).scalar_one_or_none()
        if call is not None and call.dial_claimed_at:
            return {"status": call.status, "call_sid": call.call_sid}
        if call is None or call.status != CallStatusEnum.PROCESSING:
            return {"status": CallStatusEnum.CANCELLED, "message": "call no longer processing"}
        if call.campaign_id is not None:
            campaign_status = (
                await db.execute(select(Campaign.status).where(Campaign.id == call.campaign_id))
            ).scalar_one_or_none()
            if campaign_status == CampaignStatusEnum.STOPPED:
                call.status = CallStatusEnum.CANCELLED
                await db.commit()
                logger.info(f"Call {job_id} rate-limited — cancelled (campaign stopped)")
                return {"status": CallStatusEnum.CANCELLED, "message": "Кампания остановлена"}
        if call.campaign_id is not None or call.schedule_type == ScheduleTypeEnum.SCHEDULED:
            call.status = CallStatusEnum.QUEUED
            await db.commit()
            logger.info(f"Call {job_id} rate-limited — requeued for the next dial tick")
            return {"status": CallStatusEnum.QUEUED, "message": "rate-limited, requeued"}
        call.status = CallStatusEnum.ERROR
        call.error = "rate limit: no origination slot before deadline"
        await db.commit()
        logger.warning(f"Call {job_id} rate-limited with no requeue path — marked ERROR")
        return {"status": CallStatusEnum.ERROR, "message": "rate limit"}


async def _initiate_livekit_call(
    job_id: UUID,
    called_number: str,
    outgoing_number: str,
    trunk_id: str | None,
) -> str:
    room_name = outbound_room_name(job_id)
    if not await LiveKitControlClient().dial_outbound(
        room_name=room_name,
        to_number=called_number,
        from_number=outgoing_number,
        trunk_id=trunk_id,
    ):
        raise RuntimeError(f"LiveKit outbound origination failed for call {job_id}")
    return room_name
