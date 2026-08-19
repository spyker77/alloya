import logging
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.ai.models import DEFAULT_AGENT_MODEL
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
from src.infrastructure.storage import get_file
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.models.call import Call
from src.models.message import Message
from src.schemas.role_config import ROLE_CONFIGS
from src.services.cost_tracking import CostService
from src.services.knowledge_extraction import extract_off_loop
from src.taskiq import broker

logger = logging.getLogger(__name__)


MAX_KNOWLEDGE_CHARS = 30_000  # bounds a pathological KB; reflection is off-band so this is cost, not latency


def _format_transcript(messages: list[Message]) -> str:
    lines: list[str] = []
    for m in messages:
        if m.speaker == SpeakerEnum.CALLER:
            lines.append(f"Собеседник: {m.content}")
        elif m.speaker == SpeakerEnum.ASSISTANT:
            lines.append(f"Ассистент: {m.content}")
    return "\n".join(lines)


async def _knowledge_excerpt(storage_keys: list[str]) -> str:
    parts: list[str] = []
    total = 0
    for key in storage_keys:
        if total >= MAX_KNOWLEDGE_CHARS:
            break
        try:
            raw = await get_file(key)
        except Exception:
            logger.warning(f"Reflection: could not read knowledge {key}")
            continue
        if not raw:
            continue
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError:
            decoded = (await extract_off_loop(PurePosixPath(key).name, raw)).text
            if decoded is None:
                logger.warning(f"Reflection: knowledge {key} is neither text nor extractable; no facts from it")
                continue
        text = decoded[: MAX_KNOWLEDGE_CHARS - total]
        parts.append(text)
        total += len(text)
    return "\n\n".join(parts)


@broker.task
async def reflect_on_call_task(call_id: str) -> dict[str, Any]:
    call_uuid = UUID(call_id)

    async with db_context() as db:
        result = await db.execute(
            select(Call)
            .options(
                selectinload(Call.messages),
                selectinload(Call.assistant).selectinload(Assistant.guidelines),
                selectinload(Call.assistant).selectinload(Assistant.knowledge_documents),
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
        if outcome is None:
            return {"status": "skipped", "reason": "no_outcome"}

        knowledge_keys = [d.storage_key for d in assistant.knowledge_documents]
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
        knowledge = await _knowledge_excerpt(knowledge_keys)
        reflection = await run_reflection(
            role=role,
            role_name=config.name,
            transcript=transcript,
            outcome=outcome,
            outcome_summary=outcome_summary,
            sentiment=sentiment,
            sentiment_score=sentiment_score,
            existing_guidelines=existing_active,
            knowledge=knowledge,
        )

        if reflection is None:
            return {"status": "failed", "reason": "reflection_error"}

        for usage, category in (
            (reflection.reflection_usage, CostCategoryEnum.SELF_LEARNING),
            (reflection.dedup_usage, CostCategoryEnum.SELF_LEARNING_DEDUP),
        ):
            if usage:
                await CostService.record_chat_completion(
                    workspace_id,
                    call_uuid,
                    category,
                    DEFAULT_AGENT_MODEL,
                    usage.input_tokens,
                    usage.output_tokens,
                    cached_tokens=usage.cache_read_tokens,
                )

        new_guidelines = list(reflection.output.guidelines)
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
