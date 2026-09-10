import asyncio
import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, update

import src.taskiq.tasks.knowledge as knowledge_tasks
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncReasonEnum, KnowledgeSyncStatusEnum
from src.infrastructure.db import db_context
from src.infrastructure.storage import get_file, save_file
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.models.pending_external_deletion import PendingExternalDeletion
from src.schemas.assistant import AssistantUpdate
from src.services.assistant import AssistantService
from src.services.knowledge import (
    MAX_ATTACHMENT_RECONCILIATIONS,
    MAX_CONCURRENT_STORE_CALLS,
    KnowledgeAttachmentTarget,
    KnowledgeDeletionError,
    KnowledgeService,
)
from src.services.knowledge_backends import get_knowledge_backend


async def test_ensure_store_reuses_winner_when_instance_is_stale(db_session, create_assistant, monkeypatch):
    service = KnowledgeService(db_session)
    assistant = await create_assistant()
    assert assistant.vector_store_id is None

    await db_session.execute(
        update(Assistant)
        .where(Assistant.id == assistant.id)
        .values(vector_store_id="vs-winner")
        .execution_options(synchronize_session=False)  # keep the in-memory instance stale (None)
    )
    await db_session.commit()
    assert assistant.vector_store_id is None  # still stale in memory

    create_spy = AsyncMock()
    monkeypatch.setattr(service.backend, "create_store", create_spy)

    store_id = await service._ensure_assistant_store(assistant)

    assert store_id == "vs-winner"
    create_spy.assert_not_awaited()  # reused the winner's store, no duplicate create


async def test_ensure_store_deletes_store_if_commit_fails(db_session, create_assistant, monkeypatch):
    service = KnowledgeService(db_session)
    assistant = await create_assistant()

    monkeypatch.setattr(service.backend, "create_store", AsyncMock(return_value="vs-orphan"))
    delete_spy = AsyncMock()
    monkeypatch.setattr(service.backend, "delete_store", delete_spy)
    commit = service.db.commit
    calls = 0

    async def fail_publication():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("commit boom")
        await commit()

    monkeypatch.setattr(service.db, "commit", fail_publication)

    with pytest.raises(RuntimeError):
        await service._ensure_assistant_store(assistant)

    delete_spy.assert_awaited_once_with("vs-orphan")


async def test_upload_document_creates_record(db_session, test_user):
    knowledge_service = KnowledgeService(db_session)
    doc = await knowledge_service.upload_document(
        workspace_id=test_user.workspace_id,
        filename="test.txt",
        content_type="text/plain",
        file_data=b"This is test content for the knowledge base.",
    )

    assert doc is not None
    assert doc.filename == "test.txt"
    assert doc.workspace_id == test_user.workspace_id
    assert doc.status == KnowledgeDocumentStatusEnum.PROCESSING


async def test_upload_document_stores_file(db_session, test_user):
    knowledge_service = KnowledgeService(db_session)
    doc = await knowledge_service.upload_document(
        workspace_id=test_user.workspace_id,
        filename="test.txt",
        content_type="text/plain",
        file_data=b"Content to store.",
    )

    assert await get_file(doc.storage_key) == b"Content to store."


async def test_list_documents_returns_workspace_docs(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    for i in range(3):
        await create_knowledge_document(filename=f"doc{i}.txt")

    _items, total = await knowledge_service.list_documents(test_user.workspace_id)
    assert total == 3


async def test_list_documents_ignores_other_workspace(
    db_session,
    create_test_user,
    create_knowledge_document,
    test_user,
):
    knowledge_service = KnowledgeService(db_session)
    other_user = await create_test_user()
    await create_knowledge_document(owner=other_user, filename="other.txt")

    _items, total = await knowledge_service.list_documents(test_user.workspace_id)
    assert total == 0


async def test_delete_document_removes_record_and_storage(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="to_delete.txt")
    await save_file(doc.storage_key, b"test content", content_type="text/plain")

    result = await knowledge_service.delete_document(doc.id, test_user.workspace_id)

    assert result is True
    assert await knowledge_service.get_document_by_id(doc.id, test_user.workspace_id) is None
    assert await get_file(doc.storage_key) is None


async def test_delete_document_detaches_from_assistant_store(
    db_session,
    create_knowledge_document,
    create_assistant,
    test_user,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="shared.txt", content_type="text/plain")
    await service.process_document(doc, b"content for assistant store")

    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await service.link_document_to_assistant(assistant, doc)
    await db_session.commit()
    store_id = assistant.vector_store_id
    assert store_id is not None
    assert doc.vector_store_file_id in await service.backend.attached_file_ids(store_id)

    await service.delete_document(doc.id, test_user.workspace_id)

    assert await service.backend.attached_file_ids(store_id) == set()


async def test_delete_document_never_reports_success_when_a_store_still_has_the_file(
    db_session,
    create_knowledge_document,
    create_assistant,
    test_user,
    monkeypatch,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="must-go.txt", content_type="text/plain")
    await save_file(doc.storage_key, b"private fact", content_type="text/plain")
    await service.process_document(doc, b"private fact")
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await service.link_document_to_assistant(assistant, doc)
    await db_session.commit()
    doc_id = doc.id
    storage_key = doc.storage_key

    monkeypatch.setattr(service.backend, "detach", AsyncMock(side_effect=RuntimeError("provider unavailable")))
    delete_provider_file = AsyncMock()
    monkeypatch.setattr(service.backend, "delete_file", delete_provider_file)

    with pytest.raises(KnowledgeDeletionError):
        await service.delete_document(doc_id, test_user.workspace_id)

    assert await service.get_document_by_id(doc_id, test_user.workspace_id) is not None
    assert await get_file(storage_key) == b"private fact"
    delete_provider_file.assert_not_awaited()


async def test_delete_document_keeps_a_retry_handle_when_source_storage_delete_fails(
    db_session,
    create_knowledge_document,
    test_user,
    monkeypatch,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="retry.txt", content_type="text/plain")
    await service.process_document(doc, b"private fact")
    doc_id = doc.id
    monkeypatch.setattr("src.services.knowledge.delete_file", AsyncMock(side_effect=RuntimeError("S3 down")))

    with pytest.raises(KnowledgeDeletionError):
        await service.delete_document(doc_id, test_user.workspace_id)

    assert await service.get_document_by_id(doc_id, test_user.workspace_id) is not None


async def test_delete_document_not_found(db_session, test_user):
    assert await KnowledgeService(db_session).delete_document(uuid4(), test_user.workspace_id) is False


async def test_assistant_has_documents(db_session, test_user, create_knowledge_document, create_assistant):
    assistant = await create_assistant()
    service = KnowledgeService(db_session)
    assert await service.assistant_has_documents(assistant.id) is False

    doc = await create_knowledge_document()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await db_session.commit()

    assert await service.assistant_has_documents(assistant.id) is True


async def test_link_creates_assistant_store_lazily(db_session, create_knowledge_document, create_assistant):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    await service.process_document(doc, b"content")
    assistant = await create_assistant()
    assert assistant.vector_store_id is None
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )

    await service.link_document_to_assistant(assistant, doc)

    assert assistant.vector_store_id is not None
    assert doc.vector_store_file_id in await service.backend.attached_file_ids(assistant.vector_store_id)


async def test_link_is_deferred_when_doc_has_no_file_id(db_session, create_knowledge_document, create_assistant):
    service = KnowledgeService(db_session)
    # Doc with no Yandex file yet (still PROCESSING).
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    assert doc.vector_store_file_id is None
    assistant = await create_assistant()

    await service.link_document_to_assistant(assistant, doc)

    # No store created — link deferred until process_document populates file_id.
    assert assistant.vector_store_id is None


async def test_process_document_is_idempotent_on_retry(db_session, create_knowledge_document, monkeypatch):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)

    calls = {"n": 0}
    real_upload = service.backend.upload_file

    async def counting_upload(filename, data, content_type):
        calls["n"] += 1
        return await real_upload(filename, data, content_type)

    monkeypatch.setattr(service.backend, "upload_file", counting_upload)

    await service.process_document(doc, b"first try")
    first_file_id = doc.vector_store_file_id
    assert first_file_id is not None

    await service.process_document(doc, b"second try")
    assert doc.vector_store_file_id == first_file_id
    assert calls["n"] == 1


async def test_process_document_returns_linked_assistant_ids(
    db_session,
    create_knowledge_document,
    create_assistant,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await db_session.commit()

    assistant_ids = await service.process_document(doc, b"content for delayed link")

    assert doc.vector_store_file_id is not None
    assert assistant_ids == [assistant.id]


async def test_unlink_detaches_from_assistant_store(db_session, create_knowledge_document, create_assistant):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(content_type="text/plain")
    await service.process_document(doc, b"content")
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )
    await service.link_document_to_assistant(assistant, doc)
    store_id = assistant.vector_store_id

    await db_session.execute(
        delete(assistant_knowledge_documents).where(assistant_knowledge_documents.c.assistant_id == assistant.id)
    )
    await db_session.commit()
    await service.unlink_document_from_assistant(assistant, doc)

    assert await service.backend.attached_file_ids(store_id) == set()


async def test_get_assistant_vector_store_id_returns_id_after_link(
    db_session,
    create_knowledge_document,
    create_assistant,
):
    service = KnowledgeService(db_session)
    assistant = await create_assistant()
    assert await service.get_assistant_vector_store_id(assistant.id) is None

    doc = await create_knowledge_document(content_type="text/plain")
    await service.process_document(doc, b"content")
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )
    await service.link_document_to_assistant(assistant, doc)

    assert await service.get_assistant_vector_store_id(assistant.id) is not None


async def test_reindex_assistant_store_attaches_missing_docs(db_session, create_knowledge_document, create_assistant):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    await service.process_document(doc, b"content")
    assistant = await create_assistant()
    # Wire M2M without triggering link → simulates out-of-sync state
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await db_session.commit()
    assert assistant.vector_store_id is None  # no store yet

    result = await service.reindex_assistant_store(assistant.id, KnowledgeSyncReasonEnum.SYNC_MISMATCH)

    assert result.processed == 1
    assert result.failed == 0
    await db_session.refresh(assistant)
    assert assistant.vector_store_id is not None
    assert doc.vector_store_file_id in await service.backend.attached_file_ids(assistant.vector_store_id)


async def test_reindex_assistant_store_skips_when_no_linked_docs(db_session, create_assistant):
    service = KnowledgeService(db_session)
    assistant = await create_assistant()

    result = await service.reindex_assistant_store(assistant.id, KnowledgeSyncReasonEnum.MANUAL)
    assert result.processed == 0
    assert result.failed == 0


async def test_purge_assistant_index_wipes_store_and_recreates_on_reindex(
    db_session,
    create_knowledge_document,
    create_assistant,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    await save_file(doc.storage_key, b"reindex-source", content_type="text/plain")
    await service.process_document(doc, b"reindex-source")
    assistant = await create_assistant()
    # Wire M2M so reindex_assistant_store finds the linked doc post-purge.
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await service.link_document_to_assistant(assistant, doc)
    prior_store = assistant.vector_store_id
    assert prior_store is not None

    result = await service.purge_assistant_index(assistant.id, reindex=True)
    fresh = (await db_session.execute(select(Assistant).where(Assistant.id == assistant.id))).scalar_one()
    assert fresh.vector_store_id is not None
    assert fresh.vector_store_id != prior_store
    assert result is not None
    assert result.processed == 1


async def test_purge_assistant_index_no_reindex_leaves_empty(db_session, create_knowledge_document, create_assistant):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    await service.process_document(doc, b"content")
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )
    await service.link_document_to_assistant(assistant, doc)

    result = await service.purge_assistant_index(assistant.id, reindex=False)

    assert result is None
    await db_session.refresh(assistant)
    assert assistant.vector_store_id is None


async def test_purge_assistant_index_idempotent_when_no_store(db_session, create_assistant):
    service = KnowledgeService(db_session)
    assistant = await create_assistant()
    result = await service.purge_assistant_index(assistant.id, reindex=False)
    assert result is None


async def test_reindex_skips_entirely_when_the_store_cannot_be_listed(
    db_session,
    create_knowledge_document,
    create_assistant,
    monkeypatch,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="a.txt", content_type="text/plain")
    await service.process_document(doc, b"body")
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await service.link_document_to_assistant(assistant, doc)
    await db_session.commit()

    attached: list[tuple[str, str]] = []

    async def boom(_store_id):
        raise RuntimeError("503 UNAVAILABLE: Too many concurrent requests")

    async def record(store_id, file_id):
        attached.append((store_id, file_id))

    monkeypatch.setattr(service.backend, "attached_file_ids", boom)
    monkeypatch.setattr(service.backend, "attach", record)

    outcome = await service.reindex_assistant_store(assistant.id, KnowledgeSyncReasonEnum.SYNC_MISMATCH)

    assert attached == []
    assert outcome.status == KnowledgeSyncStatusEnum.SKIPPED
    assert outcome.reason == KnowledgeSyncReasonEnum.STORE_UNREADABLE


async def test_reindex_bounds_how_many_attaches_run_at_once(
    db_session,
    create_knowledge_document,
    create_assistant,
    monkeypatch,
):
    documents = 12
    service = KnowledgeService(db_session)
    assistant = await create_assistant()
    for i in range(documents):
        doc = await create_knowledge_document(filename=f"doc{i}.txt", content_type="text/plain")
        await service.process_document(doc, b"body")
        await db_session.execute(
            assistant_knowledge_documents.insert().values(
                assistant_id=assistant.id,
                knowledge_document_id=doc.id,
            )
        )
    await db_session.commit()

    live = concurrent_peak = 0

    async def slow_attach(store_id, file_id):
        nonlocal live, concurrent_peak
        live += 1
        concurrent_peak = max(concurrent_peak, live)
        await asyncio.sleep(0.01)
        live -= 1

    monkeypatch.setattr(service.backend, "attached_file_ids", lambda _s: _empty_set())
    monkeypatch.setattr(service.backend, "attach", slow_attach)

    await service.reindex_assistant_store(assistant.id, KnowledgeSyncReasonEnum.SYNC_MISMATCH)

    assert concurrent_peak <= MAX_CONCURRENT_STORE_CALLS
    assert MAX_CONCURRENT_STORE_CALLS <= 8
    assert concurrent_peak < documents


async def _empty_set() -> set[str]:
    return set()


async def test_delete_document_keeps_the_retry_handle_after_a_failed_detach(
    db_session,
    create_knowledge_document,
    create_assistant,
    test_user,
    monkeypatch,
    caplog,
):
    service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="d.txt", content_type="text/plain")
    await service.process_document(doc, b"body")
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await service.link_document_to_assistant(assistant, doc)
    await db_session.commit()
    doc_id = doc.id

    async def refuse(_store, _file):
        raise RuntimeError("yandex hiccup")

    monkeypatch.setattr(service.backend, "detach", refuse)

    with caplog.at_level(logging.ERROR), pytest.raises(KnowledgeDeletionError):
        await service.delete_document(doc_id, test_user.workspace_id)

    remaining = await db_session.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))
    assert remaining.scalar_one_or_none() is not None
    assert any("Knowledge deletion incomplete" in r.message for r in caplog.records)


@dataclass
class KnowledgeRace:
    assistant: Assistant
    documents: list[KnowledgeDocument]
    store_id: str
    current_session: ContextVar = field(default_factory=lambda: ContextVar("knowledge_race_session"))
    pids: set[int] = field(default_factory=set)

    @asynccontextmanager
    async def session(self):
        async with db_context() as db:
            token = self.current_session.set(db)
            self.pids.add(await db.scalar(select(func.pg_backend_pid())))
            await db.commit()
            try:
                yield db
            finally:
                self.current_session.reset(token)

    def assert_released(self):
        assert not self.current_session.get().in_transaction()

    async def save(self, documents):
        async with self.session() as db:
            return await AssistantService(db).update_assistant(
                self.assistant.id,
                AssistantUpdate(knowledge_document_ids=[doc.id for doc in documents]),
                self.assistant.workspace_id,
            )

    async def selected(self):
        async with db_context() as db:
            return set(
                await db.scalars(
                    select(assistant_knowledge_documents.c.knowledge_document_id).where(
                        assistant_knowledge_documents.c.assistant_id == self.assistant.id
                    )
                )
            )


@pytest.fixture
async def knowledge_race(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_update_provider_mocks,
    monkeypatch,
):
    assistant = committed_billing_assistant
    docs = committed_assistant_documents
    backend = get_knowledge_backend()
    store_id = await backend.create_store(label=f"assistant_{assistant.id}")
    async with db_context() as db:
        await db.execute(update(Assistant).where(Assistant.id == assistant.id).values(vector_store_id=store_id))
        for doc in docs:
            file_id = await backend.upload_file(doc.filename, b"private fact", doc.content_type)
            doc.vector_store_file_id = file_id
            await db.execute(
                update(KnowledgeDocument).where(KnowledgeDocument.id == doc.id).values(vector_store_file_id=file_id)
            )
        await db.execute(
            assistant_knowledge_documents.insert(),
            [{"assistant_id": assistant.id, "knowledge_document_id": doc.id} for doc in docs],
        )
        await db.commit()
    await backend.attach(store_id, docs[1].vector_store_file_id)
    race = KnowledgeRace(assistant, docs, store_id)
    monkeypatch.setattr("src.services.knowledge.get_knowledge_backend", lambda: backend)
    monkeypatch.setattr(knowledge_tasks, "db_context", race.session)
    yield race, backend


@pytest.mark.parametrize("entry", ["queued", "reindex"])
@pytest.mark.parametrize("order", ["removed_before", "attach_inflight", "attached_before_removal"])
async def test_committed_removal_wins_every_attachment_order(knowledge_race, monkeypatch, entry, order):
    race, backend = knowledge_race
    removed, kept = race.documents
    entered, resume = asyncio.Event(), asyncio.Event()
    attach, detach, list_files = backend.attach, backend.detach, backend.attached_file_ids

    async def delayed_attach(store_id, file_id):
        race.assert_released()
        if order == "attach_inflight" and file_id == removed.vector_store_file_id and not entered.is_set():
            entered.set()
            await resume.wait()
        await attach(store_id, file_id)

    async def checked_detach(store_id, file_id):
        race.assert_released()
        assert removed.id not in await race.selected()
        await detach(store_id, file_id)

    async def checked_list(store_id):
        race.assert_released()
        return await list_files(store_id)

    monkeypatch.setattr(backend, "attach", delayed_attach)
    monkeypatch.setattr(backend, "detach", checked_detach)
    monkeypatch.setattr(backend, "attached_file_ids", checked_list)

    async def worker():
        if entry == "queued":
            result = await knowledge_tasks.attach_documents_to_assistant_task(str(race.assistant.id), [str(removed.id)])
            return result["attached"], result["failed"]
        async with race.session() as db:
            result = await KnowledgeService(db).reindex_assistant_store(
                race.assistant.id,
                KnowledgeSyncReasonEnum.MANUAL,
            )
            return result.processed, result.failed

    async with asyncio.timeout(15):
        if order == "removed_before":
            await race.save([kept])
            outcome = await worker()
        elif order == "attached_before_removal":
            outcome = await worker()
            await race.save([kept])
        else:
            async with asyncio.TaskGroup() as group:
                work = group.create_task(worker())
                await entered.wait()
                await race.save([kept])
                resume.set()
            outcome = work.result()
    assert outcome == (int(order == "attached_before_removal"), 0)
    assert await race.selected() == {kept.id}
    assert await list_files(race.store_id) == {kept.vector_store_file_id}
    assert len(race.pids) >= 2


@pytest.mark.parametrize("readd_during", ["removal_detach", "compensating_detach"])
async def test_late_detach_repairs_a_committed_readd(knowledge_race, monkeypatch, readd_during):
    race, backend = knowledge_race
    removed, kept = race.documents
    entered, resume = asyncio.Event(), asyncio.Event()
    attach_started, resume_attach = asyncio.Event(), asyncio.Event()
    attach, detach = backend.attach, backend.detach
    held_detach = False

    async def delayed_attach(store_id, file_id):
        race.assert_released()
        if (
            readd_during == "compensating_detach"
            and file_id == removed.vector_store_file_id
            and not attach_started.is_set()
        ):
            attach_started.set()
            await resume_attach.wait()
        await attach(store_id, file_id)

    async def delayed_detach(store_id, file_id):
        nonlocal held_detach
        race.assert_released()
        hold = readd_during == "removal_detach" or resume_attach.is_set()
        if hold and not held_detach and file_id == removed.vector_store_file_id:
            held_detach = True
            entered.set()
            await resume.wait()
        await detach(store_id, file_id)

    monkeypatch.setattr(backend, "attach", delayed_attach)
    monkeypatch.setattr(backend, "detach", delayed_detach)

    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        if readd_during == "removal_detach":
            work = group.create_task(race.save([kept]))
        else:
            work = group.create_task(
                knowledge_tasks.attach_documents_to_assistant_task(str(race.assistant.id), [str(removed.id)])
            )
            await attach_started.wait()
            await race.save([kept])
            resume_attach.set()
        await entered.wait()
        await race.save([removed, kept])
        result = await knowledge_tasks.attach_documents_to_assistant_task(str(race.assistant.id), [str(removed.id)])
        assert result["attached"] == 1
        resume.set()
    assert work.result() is not None
    assert await race.selected() == {removed.id, kept.id}
    assert await backend.attached_file_ids(race.store_id) == {doc.vector_store_file_id for doc in race.documents}


@pytest.mark.parametrize("replacement", [False, True])
async def test_postcommit_removal_failure_is_not_success_and_cannot_clear_replacement(
    knowledge_race,
    monkeypatch,
    replacement,
):
    race, backend = knowledge_race
    removed, kept = race.documents
    await backend.attach(race.store_id, removed.vector_store_file_id)
    replacement_id = await backend.create_store(label="replacement") if replacement else None

    async def fail_detach(store_id, file_id):
        race.assert_released()
        assert await race.selected() == {kept.id}
        if replacement:
            async with db_context() as db:
                await db.execute(
                    update(Assistant).where(Assistant.id == race.assistant.id).values(vector_store_id=replacement_id)
                )
                await db.commit()
        raise RuntimeError("provider detach failed")

    monkeypatch.setattr(backend, "detach", fail_detach)
    with pytest.raises(KnowledgeDeletionError):
        await race.save([kept])
    async with db_context() as db:
        assistant = await db.get(Assistant, race.assistant.id)
        assert assistant.vector_store_id == replacement_id
        cleanup = await db.scalar(
            select(PendingExternalDeletion).where(
                PendingExternalDeletion.kind == ExternalObjectKindEnum.VECTOR_STORE,
                PendingExternalDeletion.reference == race.store_id,
            )
        )
        assert cleanup is not None
    assert await race.selected() == {kept.id}
    assert removed.vector_store_file_id in await backend.attached_file_ids(race.store_id)


async def test_removal_captures_a_store_published_after_its_initial_read(knowledge_race, monkeypatch):
    race, backend = knowledge_race
    removed, kept = race.documents
    async with db_context() as db:
        await db.execute(update(Assistant).where(Assistant.id == race.assistant.id).values(vector_store_id=None))
        await db.commit()
    staged, resume = asyncio.Event(), asyncio.Event()
    sync = AssistantService._sync_knowledge_documents
    create_store = backend.create_store

    async def pause_before_commit(service, assistant, document_ids, workspace_id):
        assert assistant.vector_store_id is None
        outcome = await sync(service, assistant, document_ids, workspace_id)
        staged.set()
        await resume.wait()
        return outcome

    async def checked_create(label):
        race.assert_released()
        return await create_store(label)

    monkeypatch.setattr(AssistantService, "_sync_knowledge_documents", pause_before_commit)
    monkeypatch.setattr(backend, "create_store", checked_create)
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        group.create_task(race.save([kept]))
        await staged.wait()
        outcome = await knowledge_tasks.attach_documents_to_assistant_task(str(race.assistant.id), [str(removed.id)])
        assert outcome["attached"] == 1
        resume.set()
    async with db_context() as db:
        store_id = await db.scalar(select(Assistant.vector_store_id).where(Assistant.id == race.assistant.id))
    assert store_id is not None
    assert removed.vector_store_file_id not in await backend.attached_file_ids(store_id)
    assert await race.selected() == {kept.id}


@pytest.mark.parametrize("committed", [False, True])
async def test_store_publication_lost_ack_does_not_delete_an_adopted_store(knowledge_race, monkeypatch, committed):
    race, backend = knowledge_race
    async with db_context() as db:
        await db.execute(update(Assistant).where(Assistant.id == race.assistant.id).values(vector_store_id=None))
        await db.commit()
    created, deleted = [], []
    create_store, delete_store = backend.create_store, backend.delete_store

    async def create(label):
        race.assert_released()
        store_id = await create_store(label)
        created.append(store_id)
        return store_id

    async def remove(store_id):
        race.assert_released()
        deleted.append(store_id)
        await delete_store(store_id)

    monkeypatch.setattr(backend, "create_store", create)
    monkeypatch.setattr(backend, "delete_store", remove)
    async with race.session() as db:
        assistant = await db.get(Assistant, race.assistant.id)
        commit = db.commit
        calls = 0

        async def lose_ack():
            nonlocal calls
            calls += 1
            if calls == 2:
                if committed:
                    await commit()
                raise RuntimeError("lost publication acknowledgement")
            await commit()

        monkeypatch.setattr(db, "commit", lose_ack)
        with pytest.raises(RuntimeError, match="lost publication acknowledgement"):
            await KnowledgeService(db)._ensure_assistant_store(assistant)
    assert len(created) == 1
    assert deleted == ([] if committed else created)
    async with db_context() as db:
        store_id = await db.scalar(select(Assistant.vector_store_id).where(Assistant.id == race.assistant.id))
    assert store_id == (created[0] if committed else None)


@pytest.mark.parametrize("order", ["attach_inflight", "attached_before_removal"])
@pytest.mark.parametrize("owner", ["document", "assistant"])
async def test_deletion_closes_late_attachment_without_holding_a_transaction(knowledge_race, monkeypatch, order, owner):
    race, backend = knowledge_race
    removed, kept = race.documents
    entered, resume = asyncio.Event(), asyncio.Event()
    attach, detach, delete_provider_file = backend.attach, backend.detach, backend.delete_file

    async def delayed_attach(store_id, file_id):
        race.assert_released()
        if order == "attach_inflight" and file_id == removed.vector_store_file_id:
            entered.set()
            await resume.wait()
        await attach(store_id, file_id)

    async def checked_detach(store_id, file_id):
        race.assert_released()
        await detach(store_id, file_id)

    async def checked_delete_file(file_id):
        race.assert_released()
        await delete_provider_file(file_id)

    async def delete_source(storage_key):
        race.assert_released()

    async def remove():
        async with race.session() as db:
            if owner == "document":
                assert await KnowledgeService(db).delete_document(removed.id, race.assistant.workspace_id)
            else:
                assert await AssistantService(db).delete_assistant(race.assistant.id, race.assistant.workspace_id)

    monkeypatch.setattr(backend, "attach", delayed_attach)
    monkeypatch.setattr(backend, "detach", checked_detach)
    monkeypatch.setattr(backend, "delete_file", checked_delete_file)
    monkeypatch.setattr("src.services.knowledge.delete_file", delete_source)
    async with asyncio.timeout(15):
        if order == "attached_before_removal":
            outcome = await knowledge_tasks.attach_documents_to_assistant_task(
                str(race.assistant.id),
                [str(removed.id)],
            )
            await remove()
        else:
            async with asyncio.TaskGroup() as group:
                work = group.create_task(
                    knowledge_tasks.attach_documents_to_assistant_task(str(race.assistant.id), [str(removed.id)])
                )
                await entered.wait()
                await remove()
                resume.set()
            outcome = work.result()
    assert outcome["attached"] == int(order == "attached_before_removal")
    assert outcome["failed"] == 0
    async with db_context() as db:
        if owner == "document":
            assert await db.get(KnowledgeDocument, removed.id) is None
        else:
            assert await db.get(Assistant, race.assistant.id) is None
    assert await race.selected() == ({kept.id} if owner == "document" else set())
    assert await backend.attached_file_ids(race.store_id) == (
        {kept.vector_store_file_id} if owner == "document" else set()
    )


async def test_document_delete_rechecks_file_adoption_during_source_io(knowledge_race, monkeypatch):
    race, backend = knowledge_race
    removed, _ = race.documents
    async with db_context() as db:
        await db.execute(
            update(KnowledgeDocument).where(KnowledgeDocument.id == removed.id).values(vector_store_file_id=None)
        )
        await db.commit()
    entered, resume = asyncio.Event(), asyncio.Event()
    deleted = []
    delete_provider_file = backend.delete_file

    async def delete_source(storage_key):
        race.assert_released()
        if not entered.is_set():
            entered.set()
            await resume.wait()

    async def checked_delete(file_id):
        race.assert_released()
        deleted.append(file_id)
        await delete_provider_file(file_id)

    async def remove():
        async with race.session() as db:
            return await KnowledgeService(db).delete_document(removed.id, race.assistant.workspace_id)

    monkeypatch.setattr("src.services.knowledge.delete_file", delete_source)
    monkeypatch.setattr(backend, "delete_file", checked_delete)
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        work = group.create_task(remove())
        await entered.wait()
        file_id = await backend.upload_file(removed.filename, b"late upload", removed.content_type)
        async with db_context() as db:
            current = await db.get(KnowledgeDocument, removed.id)
            await KnowledgeService(db).record_indexed(current, file_id)
        resume.set()
    assert work.result() is True
    assert deleted == [file_id]
    async with db_context() as db:
        assert await db.get(KnowledgeDocument, removed.id) is None


@pytest.mark.parametrize("initial", [False, True])
async def test_bounded_reconciliation_checks_after_every_compensation(monkeypatch, initial):
    target = KnowledgeAttachmentTarget(uuid4(), uuid4(), uuid4(), "fvt-reconcile", "fve-reconcile")
    service = KnowledgeService(AsyncMock())
    mutations = []
    current = initial
    reads = 0

    async def selected(_target):
        nonlocal reads
        reads += 1
        return current

    async def attach(store_id, file_id):
        nonlocal current
        mutations.append(True)
        if len(mutations) < 3:
            current = not current

    async def detach(store_id, file_id):
        nonlocal current
        mutations.append(False)
        if len(mutations) < 3:
            current = not current

    monkeypatch.setattr(service, "_attachment_selected", selected)
    monkeypatch.setattr(service.backend, "attach", attach)
    monkeypatch.setattr(service.backend, "detach", detach)
    retire = AsyncMock()
    monkeypatch.setattr(service, "_retire_store", retire)
    assert await service.reconcile_attachment(target) is initial
    assert mutations == [initial, not initial, initial]
    assert reads == 4
    retire.assert_not_awaited()


async def test_bounded_reconciliation_churn_retires_instead_of_reporting_attached(monkeypatch):
    target = KnowledgeAttachmentTarget(uuid4(), uuid4(), uuid4(), "fvt-churn", "fve-churn")
    service = KnowledgeService(AsyncMock())
    mutations = []

    async def selected(_target):
        return len(mutations) % 2 == 0

    async def attach(store_id, file_id):
        mutations.append(True)

    async def detach(store_id, file_id):
        mutations.append(False)

    monkeypatch.setattr(service, "_attachment_selected", selected)
    monkeypatch.setattr(service.backend, "attach", attach)
    monkeypatch.setattr(service.backend, "detach", detach)
    retire = AsyncMock()
    monkeypatch.setattr(service, "_retire_store", retire)
    with pytest.raises(KnowledgeDeletionError):
        await service.reconcile_attachment(target)
    assert len(mutations) == MAX_ATTACHMENT_RECONCILIATIONS
    assert mutations == [True, False, True, False]
    retire.assert_awaited_once()
    assert retire.await_args.args[:3] == (target.assistant_id, target.workspace_id, target.store_id)


async def test_committed_churn_records_failed_task_and_durable_store_cleanup(knowledge_race, monkeypatch):
    race, backend = knowledge_race
    doc = race.documents[0]
    attach, detach = backend.attach, backend.detach
    mutations = []

    async def attach_then_remove(store_id, file_id):
        race.assert_released()
        await attach(store_id, file_id)
        mutations.append(True)
        async with db_context() as db:
            await db.execute(
                delete(assistant_knowledge_documents).where(
                    assistant_knowledge_documents.c.assistant_id == race.assistant.id,
                    assistant_knowledge_documents.c.knowledge_document_id == doc.id,
                )
            )
            await db.commit()

    async def detach_then_readd(store_id, file_id):
        race.assert_released()
        await detach(store_id, file_id)
        mutations.append(False)
        async with db_context() as db:
            await db.execute(
                assistant_knowledge_documents.insert().values(
                    assistant_id=race.assistant.id, knowledge_document_id=doc.id
                )
            )
            await db.commit()

    monkeypatch.setattr(backend, "attach", attach_then_remove)
    monkeypatch.setattr(backend, "detach", detach_then_readd)
    async with asyncio.timeout(15):
        result = await knowledge_tasks.attach_documents_to_assistant_task(str(race.assistant.id), [str(doc.id)])
    assert result == {"status": "error", "attached": 0, "failed": 1, "skipped": 0}
    assert mutations == [True, False, True, False]
    async with db_context() as db:
        assert await KnowledgeService(db).get_assistant_vector_store_id(race.assistant.id) is None
        assert (
            await db.scalar(
                select(PendingExternalDeletion.reference).where(PendingExternalDeletion.reference == race.store_id)
            )
            == race.store_id
        )


@pytest.mark.parametrize("failure", ["detach", "source"])
async def test_document_deletion_failure_keeps_the_retry_row_after_association_commit(
    knowledge_race,
    monkeypatch,
    failure,
):
    race, backend = knowledge_race
    removed, kept = race.documents
    await backend.attach(race.store_id, removed.vector_store_file_id)

    async def fail_detach(store_id, file_id):
        race.assert_released()
        assert await race.selected() == {kept.id}
        raise RuntimeError("provider detach unavailable")

    async def delete_source(storage_key):
        race.assert_released()
        assert await race.selected() == {kept.id}
        if failure == "source":
            raise RuntimeError("source storage unavailable")

    if failure == "detach":
        monkeypatch.setattr(backend, "detach", fail_detach)
    monkeypatch.setattr("src.services.knowledge.delete_file", delete_source)
    async with race.session() as db:
        with pytest.raises(KnowledgeDeletionError):
            await KnowledgeService(db).delete_document(removed.id, race.assistant.workspace_id)
    async with db_context() as db:
        doc = await db.get(KnowledgeDocument, removed.id)
        assert doc is not None
        assert doc.vector_store_file_id == removed.vector_store_file_id
        assert doc.storage_key == removed.storage_key
        assert await KnowledgeService(db).get_assistant_vector_store_id(race.assistant.id) == (
            None if failure == "detach" else race.store_id
        )
    assert await race.selected() == {kept.id}
