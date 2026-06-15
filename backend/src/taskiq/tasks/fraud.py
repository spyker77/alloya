import logging
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from src.ai.fraud_detection import classify_fraud, decide, metadata_signals
from src.ai.models import DEFAULT_AGENT_MODEL
from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.handlers.call_helpers.messages import MessageInput
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.models.call import Call
from src.services.cost_tracking import CostService
from src.services.email import send_fraud_alert_email
from src.taskiq import broker
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)

FRAUD_LOCK_TTL = 3600  # one verdict per call — guards against duplicate delivery / manual re-kiq double-spend


@broker.task
async def detect_fraud_task(call_id: str) -> dict[str, Any]:
    call_uuid = UUID(call_id)

    async with redis_context() as redis:
        if not await redis.set(f"fraud:lock:{call_uuid}", "1", ex=FRAUD_LOCK_TTL, nx=True):
            return {"status": "skipped", "reason": "lock_held"}

    async with db_context() as db:
        result = await db.execute(select(Call).options(selectinload(Call.messages)).where(Call.id == call_uuid))
        call = result.unique().scalar_one_or_none()
        if not call:
            logger.error(f"Call {call_uuid} not found for fraud detection")
            return {"status": "error", "message": "Звонок не найден"}
        workspace_id = call.workspace_id
        duration = call.duration
        messages = [
            MessageInput(speaker=m.speaker, content=m.content) for m in sorted(call.messages, key=lambda m: m.sequence)
        ]
        since = utcnow() - timedelta(hours=1)
        calls_last_hour = (
            await db.execute(
                select(func.count())
                .select_from(Call)
                .where(Call.workspace_id == workspace_id, Call.created_at >= since)
            )
        ).scalar_one()

    classification = await classify_fraud(messages)
    decision = decide(classification.result if classification else None, metadata_signals(duration, calls_last_hour))

    async with db_context() as db:
        call = await db.get(Call, call_uuid)
        if call:
            call.fraud_risk_score = classification.result.risk_score if classification else None
            call.fraud_flags = decision.reasons or None
            call.fraud_risk_level = classification.result.risk_level if classification else None
            await db.commit()

    if classification and classification.usage:
        usage = classification.usage
        await CostService.record_chat_completion(
            workspace_id,
            call_uuid,
            CostCategoryEnum.FRAUD_DETECTION,
            DEFAULT_AGENT_MODEL,
            usage.input_tokens,
            usage.output_tokens,
            cached_tokens=usage.cache_read_tokens,
        )

    if decision.flagged:  # implies classification is not None — only a real verdict can flag
        risk_level = classification.result.risk_level.value
        await send_fraud_alert_email(
            to_email=CONFIG.EMAIL_OPS,
            call_id=str(call_uuid),
            workspace_id=str(workspace_id),
            severity=risk_level,
            categories=decision.reasons,
            evidence=classification.result.evidence_quote,
            dashboard_url=f"{CONFIG.PUBLIC_BASE_URL.rstrip('/')}/dashboard/calls/{call_uuid}",
        )
        logger.warning(f"Call {call_uuid} flagged for fraud ({risk_level}): {decision.reasons}")
        return {"status": "flagged", "severity": risk_level}

    return {"status": "ok", "flagged": False}
