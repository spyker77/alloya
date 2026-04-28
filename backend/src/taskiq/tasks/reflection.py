import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.ai.models import DEFAULT_CHAT_MODEL
from src.ai.self_improve import (
    MAX_ACTIVE_GUIDELINES,
    REFLECTION_LOCK_TTL,
    build_enhanced_prompt,
    normalize_guideline,
    run_reflection,
    should_reflect,
)
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.infrastructure.db import db_context
from src.infrastructure.redis import redis_context
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.models.call import Call
from src.models.message import Message
from src.schemas.role_config import ROLE_CONFIGS
from src.services.cost_tracking import CostService
from src.taskiq import broker

logger = logging.getLogger(__name__)


def _format_transcript(messages: list[Message]) -> str:
    lines: list[str] = []
    for m in messages:
        if m.speaker == SpeakerEnum.CALLER:
            lines.append(f"Собеседник: {m.content}")
        elif m.speaker == SpeakerEnum.ASSISTANT:
            lines.append(f"Ассистент: {m.content}")
    return "\n".join(lines)


@broker.task
async def reflect_on_call_task(call_id: str) -> dict[str, Any]:
    """Post-call reflection: distill behavioral guidelines from learnable calls.

    Runs asynchronously. Skips if the assistant no longer has
    ``self_improve_enabled``, if the call outcome doesn't warrant reflection,
    if the guideline capacity is already reached, or if another reflection
    for this assistant is already in flight (Redis lock, TTL 60s).
    """
    call_uuid = UUID(call_id)

    async with db_context() as db:
        result = await db.execute(
            select(Call)
            .options(
                selectinload(Call.messages),
                selectinload(Call.assistant).selectinload(Assistant.guidelines),
            )
            .where(Call.id == call_uuid)
        )
        call = result.scalar_one_or_none()

        if not call:
            logger.warning(f"Reflection skipped: call {call_uuid} not found")
            return {"status": "skipped", "reason": "call_not_found"}

        assistant = call.assistant
        if not assistant or not assistant.self_improve_enabled:
            return {"status": "skipped", "reason": "self_improve_disabled"}

        # SpeakerEnum includes TOOL_CALL and SYSTEM messages that get persisted
        # alongside CALLER/ASSISTANT turns (see src/handlers/call_helpers/messages.py).
        # `_format_transcript` only renders CALLER+ASSISTANT, so gate on that same
        # subset — otherwise a tool-heavy call with sparse conversation could pass
        # the gate and burn an LLM call on a near-empty transcript.
        messages = list(call.messages)
        conversation_messages = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)]
        if not should_reflect(call.outcome, call.sentiment, call.sentiment_score, len(conversation_messages)):
            return {"status": "skipped", "reason": "not_learnable"}

        existing_active = [g.guideline for g in assistant.guidelines if g.status == AssistantGuidelineStatusEnum.ACTIVE]
        if len(existing_active) >= MAX_ACTIVE_GUIDELINES:
            return {"status": "skipped", "reason": "capacity_reached"}

        workspace_id = assistant.workspace_id
        assistant_id = assistant.id
        role = assistant.role_type
        config = ROLE_CONFIGS[role]
        transcript = _format_transcript(messages)
        outcome = call.outcome
        outcome_summary = call.outcome_summary
        sentiment = call.sentiment
        sentiment_score = call.sentiment_score

    # Redis lock prevents concurrent reflections for the same assistant.
    lock_key = f"self_improve:lock:{assistant_id}"
    async with redis_context() as redis:
        acquired = await redis.set(lock_key, "1", ex=REFLECTION_LOCK_TTL, nx=True)
        if not acquired:
            return {"status": "skipped", "reason": "lock_held"}

    try:
        result, usage = await run_reflection(
            role=role,
            role_name=config.name,
            transcript=transcript,
            outcome=outcome,
            outcome_summary=outcome_summary,
            sentiment=sentiment,
            sentiment_score=sentiment_score,
            existing_guidelines=existing_active,
        )

        if result is None:
            return {"status": "failed", "reason": "reflection_error"}

        if usage:
            await CostService.record_chat_completion(
                workspace_id,
                call_uuid,
                CostCategoryEnum.SELF_LEARNING,
                DEFAULT_CHAT_MODEL,
                usage.input_tokens,
                usage.output_tokens,
            )

        new_guidelines = list(result.guidelines)
        if not new_guidelines:
            return {"status": "completed", "guidelines_created": 0}

        created_count = 0
        async with db_context() as db:
            existing_stmt = select(AssistantGuideline).where(
                AssistantGuideline.assistant_id == assistant_id,
                AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
            )
            existing_rows = list((await db.execute(existing_stmt)).scalars().all())
            existing_normalized = {normalize_guideline(g.guideline) for g in existing_rows}
            remaining_slots = MAX_ACTIVE_GUIDELINES - len(existing_rows)

            for g in new_guidelines:
                if remaining_slots <= 0:
                    break
                normalized = normalize_guideline(g.guideline)
                if normalized in existing_normalized:
                    continue
                db.add(
                    AssistantGuideline(
                        workspace_id=workspace_id,
                        assistant_id=assistant_id,
                        source_call_id=call_uuid,
                        guideline=g.guideline,
                        reason=g.reason,
                        transcript_excerpt=g.transcript_excerpt,
                        status=AssistantGuidelineStatusEnum.ACTIVE,
                    )
                )
                existing_normalized.add(normalized)
                created_count += 1
                remaining_slots -= 1

            if created_count > 0:
                assistant_row = (await db.execute(select(Assistant).where(Assistant.id == assistant_id))).scalar_one()

                active_stmt = (
                    select(AssistantGuideline)
                    .where(
                        AssistantGuideline.assistant_id == assistant_id,
                        AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
                    )
                    .order_by(AssistantGuideline.created_at)
                )
                all_active = list((await db.execute(active_stmt)).scalars().all())
                assistant_row.enhanced_system_prompt = build_enhanced_prompt(
                    assistant_row.system_prompt,
                    [g.guideline for g in all_active],
                )

            await db.commit()

        logger.info(f"Reflection for call {call_uuid} → {created_count} new guideline(s)")
        return {"status": "completed", "guidelines_created": created_count}
    finally:
        async with redis_context() as redis:
            await redis.delete(lock_key)
