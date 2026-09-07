import asyncio

import pytest
from sqlalchemy import func, select, update

from src.ai.agents.reflection_agent import Guideline, ReflectionResult
from src.ai.self_improve import MAX_ACTIVE_GUIDELINES, build_enhanced_prompt
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant
from src.models.assistant_guideline import AssistantGuideline
from src.services.assistant import AssistantService
from src.services.call import CallService

LESSON = "Переформулируй вопрос, если собеседник его не понял"


def _reflection(text):
    return ReflectionResult(
        lapse_turn=2,
        guidelines=[
            Guideline(
                guideline=text,
                reason="Ассистент не объяснил непонятный вопрос",
                excerpt_turn_indices=[1, 2],
            )
        ],
    )


async def _assert_projection(call, transcript, expected_count):
    async with db_context() as db:
        assistant = await db.get(Assistant, call.assistant_id)
        active = list(
            await db.scalars(
                select(AssistantGuideline)
                .where(
                    AssistantGuideline.assistant_id == assistant.id,
                    AssistantGuideline.status == AssistantGuidelineStatusEnum.ACTIVE,
                )
                .order_by(AssistantGuideline.created_at, AssistantGuideline.id)
            )
        )
        assert len(active) == expected_count
        assert assistant.enhanced_system_prompt == build_enhanced_prompt(
            assistant.system_prompt,
            [row.guideline for row in active],
        )
        config = await CallService(db).load_assistant_config(assistant.id, assistant.workspace_id)
        assert config.raw_system_prompt == assistant.enhanced_system_prompt
        for row in active:
            if row.source_call_id:
                assert row.excerpt_turns == [turn.model_dump(mode="json") for turn in transcript]


@pytest.mark.parametrize("same_call", [False, True])
async def test_concurrent_learning_deduplicates_and_applies_immediately(committed_learning_calls, same_call):
    calls, transcript = committed_learning_calls
    barrier = asyncio.Barrier(2)

    async def learn(call, text):
        async with db_context() as db:
            await db.get(Assistant, call.assistant_id)
            await barrier.wait()
            return await AssistantService(db).apply_guidelines(
                call.assistant_id,
                call.workspace_id,
                call.id,
                _reflection(text),
                transcript,
            )

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(learn(calls[0], LESSON))
        second = tasks.create_task(learn(calls[0] if same_call else calls[1], LESSON.lower() + "."))
    assert sorted([first.result(), second.result()]) == [0, 1]
    await _assert_projection(calls[0], transcript, 1)


async def test_two_stale_workers_cannot_exceed_automatic_capacity(committed_learning_calls):
    calls, transcript = committed_learning_calls
    call = calls[0]
    async with db_context() as db:
        db.add_all(
            AssistantGuideline(
                assistant_id=call.assistant_id,
                workspace_id=call.workspace_id,
                guideline=f"Существующая рекомендация {index}",
                reason="Предыдущий урок",
                excerpt_turns=[],
                status=AssistantGuidelineStatusEnum.ACTIVE,
            )
            for index in range(MAX_ACTIVE_GUIDELINES - 1)
        )
        await db.commit()

    barrier = asyncio.Barrier(2)

    async def learn(call, text):
        async with db_context() as db:
            assert await db.scalar(select(func.count()).select_from(AssistantGuideline)) == MAX_ACTIVE_GUIDELINES - 1
            await barrier.wait()
            return await AssistantService(db).apply_guidelines(
                call.assistant_id,
                call.workspace_id,
                call.id,
                _reflection(text),
                transcript,
            )

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(learn(calls[0], LESSON))
        second = tasks.create_task(learn(calls[1], "Уточни, какая часть вопроса осталась непонятной"))
    assert sorted([first.result(), second.result()]) == [0, 1]
    await _assert_projection(call, transcript, MAX_ACTIVE_GUIDELINES)


async def test_disabling_learning_invalidates_a_stale_worker(committed_learning_calls):
    calls, transcript = committed_learning_calls
    call = calls[0]
    async with db_context() as stale:
        assistant = await stale.get(Assistant, call.assistant_id)
        assert assistant.self_improve_enabled is True
        async with db_context() as owner:
            await owner.execute(
                update(Assistant).where(Assistant.id == assistant.id).values(self_improve_enabled=False)
            )
            await owner.commit()
        assert (
            await AssistantService(stale).apply_guidelines(
                assistant.id,
                call.workspace_id,
                call.id,
                _reflection(LESSON),
                transcript,
            )
            == 0
        )
    async with db_context() as db:
        assert await db.scalar(select(func.count()).select_from(AssistantGuideline)) == 0
        assert (await db.get(Assistant, call.assistant_id)).enhanced_system_prompt is None


async def test_replaying_a_reverted_source_cannot_restore_its_lesson(committed_learning_calls):
    calls, transcript = committed_learning_calls
    call = calls[0]
    async with db_context() as db:
        service = AssistantService(db)
        assert (
            await service.apply_guidelines(
                call.assistant_id,
                call.workspace_id,
                call.id,
                _reflection(LESSON),
                transcript,
            )
            == 1
        )
        row = (await db.scalars(select(AssistantGuideline))).one()
        await service.set_guideline_status(
            call.assistant_id,
            row.id,
            call.workspace_id,
            AssistantGuidelineStatusEnum.REVERTED,
        )
        assert (
            await service.apply_guidelines(
                call.assistant_id,
                call.workspace_id,
                call.id,
                _reflection(LESSON),
                transcript,
            )
            == 0
        )
        await db.refresh(row)
        assert row.status == AssistantGuidelineStatusEnum.REVERTED
        assistant = await db.get(Assistant, call.assistant_id)
        assert assistant.enhanced_system_prompt is None


async def test_invalid_evidence_rolls_back_the_whole_learning_batch(committed_learning_calls):
    calls, transcript = committed_learning_calls
    call = calls[0]
    reflection = _reflection(LESSON)
    reflection.guidelines.append(
        Guideline(
            guideline="Уточни, какая часть вопроса осталась непонятной",
            reason="Недопонимание в разговоре",
            excerpt_turn_indices=[50, 51],
        )
    )
    with pytest.raises(ValueError):
        async with db_context() as db:
            await AssistantService(db).apply_guidelines(
                call.assistant_id,
                call.workspace_id,
                call.id,
                reflection,
                transcript,
            )
    async with db_context() as db:
        assert await db.scalar(select(func.count()).select_from(AssistantGuideline)) == 0
        assert (await db.get(Assistant, call.assistant_id)).enhanced_system_prompt is None
