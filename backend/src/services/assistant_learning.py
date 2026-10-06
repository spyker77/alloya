from uuid import UUID

from sqlalchemy import Select, delete, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from src.ai.self_improve import build_enhanced_prompt
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.infrastructure.db import lock_and_refresh
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline

GUIDELINE_ERASURE_BATCH_SIZE = 500


async def rebuild_learning_prompts(db: AsyncSession, assistants: list[Assistant]) -> None:
    await db.flush()
    if not assistants:
        return
    active = await db.execute(
        select(AssistantGuideline.assistant_id, AssistantGuideline.guideline)
        .where(
            tuple_(AssistantGuideline.assistant_id, AssistantGuideline.workspace_id).in_(
                [(assistant.id, assistant.workspace_id) for assistant in assistants]
            ),
            AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
        )
        .order_by(AssistantGuideline.created_at, AssistantGuideline.id)
    )
    grouped: dict[UUID, list[str]] = {assistant.id: [] for assistant in assistants}
    for assistant_id, guideline in active:
        grouped[assistant_id].append(guideline)
    for assistant in assistants:
        guidelines = grouped[assistant.id]
        assistant.enhanced_system_prompt = (
            build_enhanced_prompt(assistant.system_prompt, guidelines)
            if assistant.system_prompt and guidelines
            else None
        )


async def erase_call_guidelines(db: AsyncSession, source_calls: Select) -> int:
    await db.flush()
    source = tuple_(AssistantGuideline.source_call_id, AssistantGuideline.workspace_id).in_(source_calls)
    last_assistant_id = None
    removed = 0
    while True:
        query = (
            select(AssistantGuideline.assistant_id, AssistantGuideline.workspace_id)
            .where(source)
            .distinct()
            .order_by(AssistantGuideline.assistant_id)
            .limit(GUIDELINE_ERASURE_BATCH_SIZE)
        )
        if last_assistant_id is not None:
            query = query.where(AssistantGuideline.assistant_id > last_assistant_id)
        owners = (await db.execute(query)).all()
        if not owners:
            break
        assistants = list(
            (
                await lock_and_refresh(
                    db,
                    select(Assistant)
                    .options(
                        load_only(
                            Assistant.id,
                            Assistant.workspace_id,
                            Assistant.system_prompt,
                            Assistant.enhanced_system_prompt,
                        )
                    )
                    .where(tuple_(Assistant.id, Assistant.workspace_id).in_(owners))
                    .order_by(Assistant.id),
                    Assistant,
                )
            ).scalars()
        )
        deleted = await db.execute(
            delete(AssistantGuideline).where(
                source,
                tuple_(AssistantGuideline.assistant_id, AssistantGuideline.workspace_id).in_(owners),
            ),
            execution_options={"synchronize_session": False},
        )
        removed += deleted.rowcount
        await rebuild_learning_prompts(db, assistants)
        last_assistant_id = owners[-1].assistant_id
    return removed
