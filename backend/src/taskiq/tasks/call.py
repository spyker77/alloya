import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.config import CONFIG
from src.enums.campaign import CampaignStatusEnum
from src.enums.telephony import DEFAULT_TELEPHONY_PROVIDER, CallStatusEnum, TelephonyProviderEnum
from src.handlers.call_helpers.telephony.livekit_control import LiveKitControlClient
from src.infrastructure.db import db_context
from src.infrastructure.numbers.factory import get_call_manager
from src.infrastructure.rate_limiter import RateLimitConfig, RateLimiter
from src.models.call import Call
from src.models.campaign import Campaign
from src.security.jwt import create_stream_token
from src.services.billing import can_workspace_make_calls
from src.services.call_session import CallSessionService
from src.taskiq import broker

logger = logging.getLogger(__name__)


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

        call.status = CallStatusEnum.PROCESSING
        await db.commit()

        called_number = call.called_number
        outgoing_number = call.outgoing_number
        provider = call.phone_number.provider if call.phone_number else DEFAULT_TELEPHONY_PROVIDER
        workspace_id = call.workspace_id
        is_test_call = call.phone_number_id is None  # test calls use the platform number → billing-exempt

    if not is_test_call:
        allowed, billing_reason = await can_workspace_make_calls(workspace_id)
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
        await RateLimiter.wait_for_token(key=rl_key, rate=rl_rate, capacity=rl_capacity)

        match provider:
            case TelephonyProviderEnum.VOXIMPLANT:
                call_sid = await _initiate_voximplant_call(job_id, called_number, outgoing_number)
            case TelephonyProviderEnum.LIVEKIT:
                call_sid = await _initiate_livekit_call(job_id, called_number, outgoing_number)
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
                    call.error = str(e)
                    await db.commit()
        except Exception:
            logger.exception("Failed to update call status")

        return {"status": CallStatusEnum.ERROR, "message": str(e)}


async def _initiate_voximplant_call(job_id: UUID, called_number: str, outgoing_number: str) -> str:
    token = create_stream_token(job_id)
    ws_url = f"wss://{CONFIG.DOMAIN}/api/webhook/call/{job_id}/media-stream?token={token}"

    result = await get_call_manager().start_outbound_call(
        rule_id=CONFIG.VOXIMPLANT_RULE_ID,
        called_number=called_number,
        outgoing_number=outgoing_number,
        call_id=str(job_id),
        ws_url=ws_url,
    )

    # Voximplant returns media_session_access_url for HTTP control of the running scenario.
    session_url = result.get("media_session_access_url", "")
    session_id = result.get("result", session_url)
    return str(session_id)


async def _initiate_livekit_call(
    job_id: UUID,
    called_number: str,
    outgoing_number: str,
) -> str:
    room_name = str(job_id)
    if not await LiveKitControlClient().dial_outbound(
        room_name=room_name,
        to_number=called_number,
        from_number=outgoing_number,
    ):
        raise RuntimeError(f"LiveKit outbound origination failed for call {job_id}")
    return room_name
