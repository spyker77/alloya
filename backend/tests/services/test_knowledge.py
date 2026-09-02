import asyncio
import logging
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncReasonEnum, KnowledgeSyncStatusEnum
from src.infrastructure.storage import get_file, save_file
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.services.knowledge import MAX_CONCURRENT_STORE_CALLS, KnowledgeDeletionError, KnowledgeService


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
    monkeypatch.setattr(service.db, "commit", AsyncMock(side_effect=RuntimeError("commit boom")))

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
    await service.link_document_to_assistant(assistant, doc)
    store_id = assistant.vector_store_id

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
