import asyncio
import logging
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from redis.exceptions import LockNotOwnedError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from src.ai.agents.reflection_agent import ExcerptTurn
from src.ai.models import DEDUP_MODEL, REFLECTION_MODEL
from src.ai.self_improve import (
    KNOWLEDGE_TIMEOUT,
    MAX_ACTIVE_GUIDELINES,
    REFLECTION_LOCK_TTL,
    run_reflection,
    should_reflect,
)
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import ExcerptSpeakerEnum, MessageKindEnum, SpeakerEnum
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


MAX_KNOWLEDGE_CHARS = 30_000


def _conversation_turns(messages: list[Message]) -> list[ExcerptTurn]:
    return [
        ExcerptTurn(
            speaker=ExcerptSpeakerEnum(message.speaker.value),
            text=message.content,
            interrupted=message.interrupted,
        )
        for message in messages
        if message.kind == MessageKindEnum.SPEECH
        and message.speaker in (SpeakerEnum.CALLER, SpeakerEnum.ASSISTANT)
        and message.content.strip()
    ]


async def _knowledge_excerpt(storage_keys: list[str]) -> str | None:
    parts: list[str] = []
    total = 0
    for key in storage_keys:
        if total >= MAX_KNOWLEDGE_CHARS:
            break
        try:
            raw = await get_file(key)
        except Exception:
            logger.warning(f"Reflection: could not read knowledge {key}")
            return None
        if not raw:
            return None
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError:
            decoded = (await extract_off_loop(PurePosixPath(key).name, raw)).text
            if decoded is None:
                logger.warning(f"Reflection: knowledge {key} is neither text nor extractable; no facts from it")
                return None
        text = decoded[: MAX_KNOWLEDGE_CHARS - total]
        parts.append(text)
        total += len(text)
    return "\n\n".join(parts)


@broker.task
async def reflect_on_call_task(call_id: str) -> dict[str, Any]:
    from src.services.assistant import AssistantService  # noqa: PLC0415

    call_uuid = UUID(call_id)

    async with db_context() as db:
        result = await db.execute(
            select(Call)
            .options(
                selectinload(Call.messages),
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

        if len(call.assistant_config_history or []) > 1:
            logger.info(f"Reflection skipped: call {call_uuid} was handed off, a lesson cannot be attributed")
            return {"status": "skipped", "reason": "handed_off"}

        messages = list(call.messages)
        transcript = _conversation_turns(messages)
        if not should_reflect(call.outcome, call.sentiment, call.sentiment_score, len(transcript)):
            return {"status": "skipped", "reason": "not_learnable"}

        existing_active = list(
            await db.scalars(
                select(AssistantGuideline.guideline)
                .where(
                    AssistantGuideline.assistant_id == assistant.id,
                    AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
                )
                .order_by(AssistantGuideline.created_at, AssistantGuideline.id)
            )
        )
        if len(existing_active) >= MAX_ACTIVE_GUIDELINES:
            return {"status": "skipped", "reason": "capacity_reached"}

        workspace_id = assistant.workspace_id
        assistant_id = assistant.id
        role = assistant.role_type
        config = ROLE_CONFIGS[role]
        outcome = call.outcome
        if outcome is None:
            return {"status": "skipped", "reason": "no_outcome"}

        knowledge_keys = [d.storage_key for d in assistant.knowledge_documents]
        outcome_summary = call.outcome_summary
        sentiment = call.sentiment
        sentiment_score = call.sentiment_score
        policy = (call.assistant_config or {}).get("system_prompt")
        if not isinstance(policy, str) or not policy.strip():
            policy = None

    lock_key = f"self_improve:lock:{assistant_id}"
    async with redis_context() as redis:
        lock = redis.lock(lock_key, timeout=REFLECTION_LOCK_TTL, blocking=False, thread_local=False)
        acquired = await lock.acquire()
        if not acquired:
            return {"status": "skipped", "reason": "lock_held"}

        try:
            try:
                async with asyncio.timeout(KNOWLEDGE_TIMEOUT):
                    knowledge = await _knowledge_excerpt(knowledge_keys)
            except TimeoutError:
                knowledge = None
            if knowledge is None:
                return {"status": "failed", "reason": "knowledge_unavailable"}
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
                policy=policy,
            )

            if reflection is None:
                return {"status": "failed", "reason": "reflection_error"}

            for usage, category, model in (
                (reflection.reflection_usage, CostCategoryEnum.SELF_LEARNING, REFLECTION_MODEL),
                (reflection.dedup_usage, CostCategoryEnum.SELF_LEARNING_DEDUP, DEDUP_MODEL),
            ):
                if usage:
                    await CostService.record_chat_completion(
                        workspace_id,
                        call_uuid,
                        category,
                        model,
                        usage.input_tokens,
                        usage.output_tokens,
                        cached_tokens=usage.cache_read_tokens,
                    )

            if reflection.output is None:
                return {"status": "failed", "reason": "verification_error"}
            if not reflection.output.guidelines:
                return {"status": "completed", "guidelines_created": 0}

            async with db_context() as db:
                created_count = await AssistantService(db).apply_guidelines(
                    assistant_id,
                    workspace_id,
                    call_uuid,
                    reflection.output,
                    transcript,
                )

            logger.info(f"Reflection for call {call_uuid} → {created_count} new guideline(s)")
            return {"status": "completed", "guidelines_created": created_count}
        finally:
            try:
                await lock.release()
            except LockNotOwnedError:
                logger.info(f"Reflection lease expired for assistant {assistant_id}")
