import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.config import CONFIG
from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.enums.telephony import (
    DEFAULT_TELEPHONY_PROVIDER,
    CallStatusEnum,
    EndCallReasonEnum,
    PhoneNumberSourceEnum,
    TelephonyProviderEnum,
)
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.handlers.call_helpers.telephony.livekit_sip_trunks import outbound_room_name
from src.infrastructure.db import db_context
from src.infrastructure.rate_limiter import RateLimitConfig, RateLimiter
from src.models.call import Call
from src.models.campaign import Campaign
from src.models.phone_number import PhoneNumber
from src.services.billing import can_workspace_make_calls
from src.services.call import CALL_SETUP_FAILED, CallSetupError
from src.services.call_session import CallSessionService
from src.services.call_state import claim_call_for_dialing
from src.services.do_not_call import DO_NOT_CALL_DETAIL, number_opted_out
from src.services.phone_number import is_platform_number
from src.taskiq import broker

logger = logging.getLogger(__name__)

BYOC_TRUNK_MISSING_ERROR = "У BYOC-номера нет исходящего SIP-транка — переподключите номер и повторите звонок"
TOKEN_WAIT_SECONDS = 30.0


@broker.task
async def process_call_task(call_id: str) -> dict[str, Any]:
    job_id = UUID(call_id)
    logger.info(f"Processing call task {job_id}")

    async with db_context() as db:
        result = await db.execute(select(Call).options(joinedload(Call.phone_number)).where(Call.id == job_id))
        call = result.scalar_one_or_none()

        if not call:
            logger.error(f"Call {job_id} not found in database")
            return {"status": CallStatusEnum.ERROR, "message": "Звонок не найден"}

        if call.campaign_id is not None:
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

        if not await claim_call_for_dialing(db, job_id):
            logger.info(f"Call {job_id} not dialled — no longer claimable (status={call.status})")
            return {"status": CallStatusEnum.CANCELLED, "message": "Звонок отменён"}

        if call.phone_number_id is None and not is_platform_number(call.outgoing_number):
            phone = (
                await db.execute(
                    select(PhoneNumber).where(
                        PhoneNumber.workspace_id == call.workspace_id,
                        PhoneNumber.phone_number == call.outgoing_number,
                    )
                )
            ).scalar_one_or_none()
            if phone is None:
                call.status = CallStatusEnum.ERROR
                call.error = "Исходящий номер больше не принадлежит рабочему пространству"
                await db.commit()
                return {"status": CallStatusEnum.ERROR, "message": call.error}
            call.phone_number_id = phone.id
            call.phone_number = phone
            await db.commit()

        called_number = call.called_number
        outgoing_number = call.outgoing_number
        provider = call.phone_number.provider if call.phone_number else DEFAULT_TELEPHONY_PROVIDER
        phone_source = call.phone_number.source if call.phone_number else None
        phone_trunk_id = call.phone_number.sip_provider_resource_id if call.phone_number else None
        workspace_id = call.workspace_id

    async with db_context() as db:
        allowed, billing_reason = await can_workspace_make_calls(db, workspace_id)
    if allowed and await number_opted_out(workspace_id, called_number):
        allowed, billing_reason = False, DO_NOT_CALL_DETAIL
    if not allowed:
        logger.warning(f"Call {job_id} not placed — billing not allowed: {billing_reason}")
        async with db_context() as db:
            blocked = (await db.execute(select(Call).where(Call.id == job_id))).scalar_one_or_none()
            if blocked:
                blocked.status = CallStatusEnum.CANCELLED
                blocked.error = billing_reason
                await db.commit()
            await CallSessionService(db).end_session(job_id)
        return {"status": CallStatusEnum.CANCELLED, "message": billing_reason}

    logger.info(f"Starting call for job {job_id} via {provider} / {CONFIG.DOMAIN}")

    try:
        rl_key, rl_rate, rl_capacity = RateLimitConfig.get_telephony_rate_limit(provider)
        try:
            await RateLimiter.wait_for_token(key=rl_key, rate=rl_rate, capacity=rl_capacity, timeout=TOKEN_WAIT_SECONDS)
        except TimeoutError:
            return await _requeue_rate_limited(job_id)

        async with db_context() as db:
            active_call = (await db.execute(select(Call).where(Call.id == job_id))).scalar_one()
            await CallSessionService(db).acquire_slot(
                call_id=job_id,
                phone_number_id=active_call.phone_number_id,
                workspace_id=active_call.workspace_id,
            )

        trunk_id: str | None = None
        if phone_source == PhoneNumberSourceEnum.BYOC_SIP:
            if not phone_trunk_id:
                raise CallSetupError(BYOC_TRUNK_MISSING_ERROR)
            trunk_id = phone_trunk_id

        match provider:
            case TelephonyProviderEnum.LIVEKIT:
                call_sid = await _initiate_livekit_call(job_id, called_number, outgoing_number, trunk_id)
            case _:
                raise ValueError(f"No outbound origination wired for telephony provider {provider}")

        async with db_context() as db:
            result = await db.execute(select(Call).where(Call.id == job_id))
            call = result.scalar_one_or_none()
            if call:
                call.call_sid = call_sid
                await db.commit()

        logger.info(f"{provider.capitalize()} call initiated with SID: {call_sid}")

        return {"status": CallStatusEnum.PROCESSING, "call_sid": call_sid}

    except Exception as e:
        logger.exception(f"Error processing call {job_id}")

        try:
            async with db_context() as db:
                result = await db.execute(select(Call).where(Call.id == job_id))
                call = result.scalar_one_or_none()
                if call:
                    call.status = CallStatusEnum.ERROR
                    call.error = str(e) if isinstance(e, CallSetupError) else CALL_SETUP_FAILED
                    await db.commit()
                    await CallSessionService(db).end_session(job_id, EndCallReasonEnum.ERROR, failed=True)
        except Exception:
            logger.exception("Failed to update call status")

        return {"status": CallStatusEnum.ERROR, "message": str(e)}


async def _requeue_rate_limited(job_id: UUID) -> dict[str, Any]:
    async with db_context() as db:
        call = (await db.execute(select(Call).where(Call.id == job_id))).scalar_one_or_none()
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
