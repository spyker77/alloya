import asyncio

import pytest
from sqlalchemy import func, select

from src.ai.self_improve import build_enhanced_prompt
from src.enums.assistant import AssistantGuidelineStatusEnum
from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.assistant_guideline import AssistantGuideline
from src.schemas.assistant import AssistantUpdate
from src.services.assistant import AssistantService
from src.services.call import CallService

LESSON = "Переформулируй вопрос, если собеседник его не понял"
UPDATED_PROMPTS = ["Помоги собеседнику записаться на приём", "Помоги собеседнику перенести запись"]


async def _add_active_guideline(assistant):
    async with db_context() as db:
        guideline = AssistantGuideline(
            assistant_id=assistant.id,
            workspace_id=assistant.workspace_id,
            guideline=LESSON,
            reason="Предыдущий урок",
            excerpt_turns=[],
            status=AssistantGuidelineStatusEnum.ACTIVE,
        )
        db.add(guideline)
        await db.flush()
        await AssistantService(db).set_guideline_status(
            assistant.id,
            guideline.id,
            assistant.workspace_id,
            AssistantGuidelineStatusEnum.ACTIVE,
        )


async def _assert_projection(assistant, expected_prompts, expected_document_ids):
    async with db_context() as db:
        current = await db.get(Assistant, assistant.id)
        assert current.system_prompt in expected_prompts
        assert current.enhanced_system_prompt == build_enhanced_prompt(current.system_prompt, [LESSON])
        config = await CallService(db).load_assistant_config(assistant.id, assistant.workspace_id)
        assert config.raw_system_prompt == current.enhanced_system_prompt
        linked = set(
            await db.scalars(
                select(assistant_knowledge_documents.c.knowledge_document_id).where(
                    assistant_knowledge_documents.c.assistant_id == assistant.id
                )
            )
        )
        assert linked == expected_document_ids


@pytest.mark.parametrize("update_prompt", [False, True])
async def test_concurrent_document_inserts_do_not_deadlock_assistant_updates(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_update_provider_mocks,
    update_prompt,
    monkeypatch,
):
    assistant = committed_billing_assistant
    documents = committed_assistant_documents
    await _add_active_guideline(assistant)
    inserted = asyncio.Barrier(2)
    backend_pids = set()
    sync_documents = AssistantService._sync_knowledge_documents

    async def sync_then_pause(service, current, document_ids, workspace_id):
        attached = await sync_documents(service, current, document_ids, workspace_id)
        assert current.id == assistant.id
        assert len(document_ids) == 1
        db = service.db
        linked_document = select(assistant_knowledge_documents.c.knowledge_document_id).where(
            assistant_knowledge_documents.c.assistant_id == assistant.id,
            assistant_knowledge_documents.c.knowledge_document_id == document_ids[0],
        )
        assert await db.scalar(linked_document) == document_ids[0]
        async with db_context() as observer:
            assert await observer.scalar(linked_document) is None
        backend_pids.add(await db.scalar(select(func.pg_backend_pid())))
        await inserted.wait()
        return attached

    monkeypatch.setattr(AssistantService, "_sync_knowledge_documents", sync_then_pause)

    async def update_document(index, document):
        async with db_context() as db:
            data = {"knowledge_document_ids": [document.id]}
            if update_prompt:
                data["system_prompt"] = UPDATED_PROMPTS[index]
            result = await AssistantService(db).update_assistant(
                assistant.id,
                AssistantUpdate(**data),
                assistant.workspace_id,
            )
            assert result is not None

    async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
        for index, document in enumerate(documents):
            requests.create_task(update_document(index, document))

    assert len(backend_pids) == 2
    await _assert_projection(
        assistant,
        UPDATED_PROMPTS if update_prompt else [assistant.system_prompt],
        {document.id for document in documents},
    )


async def test_resubmitting_a_stale_prompt_rebuilds_the_persisted_projection(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_update_provider_mocks,
    monkeypatch,
):
    assistant = committed_billing_assistant
    document = committed_assistant_documents[0]
    await _add_active_guideline(assistant)
    inserted = asyncio.Event()
    resume = asyncio.Event()
    sync_documents = AssistantService._sync_knowledge_documents

    async def sync_then_pause(service, current, document_ids, workspace_id):
        attached = await sync_documents(service, current, document_ids, workspace_id)
        assert current.id == assistant.id
        assert document_ids == [document.id]
        assert (
            await service.db.scalar(
                select(assistant_knowledge_documents.c.knowledge_document_id).where(
                    assistant_knowledge_documents.c.assistant_id == assistant.id,
                    assistant_knowledge_documents.c.knowledge_document_id == document.id,
                )
            )
            == document.id
        )
        inserted.set()
        await resume.wait()
        return attached

    monkeypatch.setattr(AssistantService, "_sync_knowledge_documents", sync_then_pause)

    async def stale_update():
        async with db_context() as db:
            result = await AssistantService(db).update_assistant(
                assistant.id,
                AssistantUpdate(system_prompt=assistant.system_prompt, knowledge_document_ids=[document.id]),
                assistant.workspace_id,
            )
            assert result is not None

    async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
        requests.create_task(stale_update())
        await inserted.wait()
        async with db_context() as db:
            assert (
                await db.scalar(
                    select(assistant_knowledge_documents.c.knowledge_document_id).where(
                        assistant_knowledge_documents.c.assistant_id == assistant.id,
                        assistant_knowledge_documents.c.knowledge_document_id == document.id,
                    )
                )
                is None
            )
            result = await AssistantService(db).update_assistant(
                assistant.id,
                AssistantUpdate(system_prompt=UPDATED_PROMPTS[0]),
                assistant.workspace_id,
            )
            assert result is not None
        resume.set()

    await _assert_projection(assistant, [assistant.system_prompt], {document.id})


async def test_prompt_rebuild_preserves_pending_document_removals(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_update_provider_mocks,
):
    assistant = committed_billing_assistant
    await _add_active_guideline(assistant)
    async with db_context() as db:
        await AssistantService(db).update_assistant(
            assistant.id,
            AssistantUpdate(knowledge_document_ids=[committed_assistant_documents[0].id]),
            assistant.workspace_id,
        )
    async with db_context() as db:
        result = await AssistantService(db).update_assistant(
            assistant.id,
            AssistantUpdate(system_prompt=UPDATED_PROMPTS[0], knowledge_document_ids=[]),
            assistant.workspace_id,
        )
        assert result is not None
    await _assert_projection(assistant, [UPDATED_PROMPTS[0]], set())
