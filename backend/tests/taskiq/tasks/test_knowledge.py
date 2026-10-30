import ast
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

import src.taskiq.tasks.knowledge as knowledge_task_module
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncStatusEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.storage import get_file, save_file
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.models.pending_external_deletion import PendingExternalDeletion
from src.services.knowledge import KnowledgeService
from src.services.knowledge_backends import get_knowledge_backend
from src.taskiq.tasks.knowledge import (
    attach_documents_to_assistant_task,
    process_knowledge_document_task,
    sync_knowledge_assistant_task,
)


@pytest.mark.parametrize("loser_fails", [False, True])
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_racing_ingestion_keeps_one_file_and_cleans_only_the_loser(
    committed_knowledge_document,
    monkeypatch,
    loser_fails,
    cleanup_fails,
):
    doc_id, workspace_id = committed_knowledge_document
    backend = get_knowledge_backend()
    both_uploading = asyncio.Barrier(2)
    winner_finished = asyncio.Event()
    uploaded, deleted = [], []

    async def upload(filename, data, content_type):
        position = len(uploaded)
        file_id = f"race-{doc_id}-{position}"
        uploaded.append(file_id)
        await both_uploading.wait()
        if position:
            await winner_finished.wait()
            if loser_fails:
                uploaded.remove(file_id)
                raise RuntimeError("upload unavailable")
        return file_id

    async def remove(file_id):
        if cleanup_fails:
            raise RuntimeError("delete unavailable")
        deleted.append(file_id)

    async def contents(key):
        return b"body"

    async def process():
        result = await process_knowledge_document_task(str(doc_id), str(workspace_id))
        if result["status"] == "success":
            winner_finished.set()
        return result

    monkeypatch.setattr(type(backend), "upload_file", staticmethod(upload))
    monkeypatch.setattr(type(backend), "delete_file", staticmethod(remove))
    monkeypatch.setattr(knowledge_task_module, "get_file", contents)
    results = await asyncio.wait_for(asyncio.gather(process(), process()), 5)

    async with async_session_maker() as db:
        doc = await db.get(KnowledgeDocument, doc_id)
        assert doc.status is KnowledgeDocumentStatusEnum.READY
        assert doc.error_message is None
        assert doc.vector_store_file_id == uploaded[0]
        pending = list(
            (
                await db.execute(
                    select(PendingExternalDeletion.reference).where(
                        PendingExternalDeletion.workspace_id == workspace_id
                    )
                )
            ).scalars()
        )
    assert sorted(result["status"] for result in results) == (
        ["error", "success"] if loser_fails else ["success", "success"]
    )
    assert set(uploaded) == {doc.vector_store_file_id, *deleted, *pending}
    assert doc.vector_store_file_id not in deleted + pending


async def test_index_adoption_refreshes_a_stale_document_from_another_session(
    committed_knowledge_document,
    monkeypatch,
):
    doc_id, _ = committed_knowledge_document
    deleted = []

    async def remove(file_id):
        deleted.append(file_id)

    monkeypatch.setattr(type(get_knowledge_backend()), "delete_file", staticmethod(remove))
    async with async_session_maker() as stale, async_session_maker() as winner:
        stale_doc = await stale.get(KnowledgeDocument, doc_id)
        winner_doc = await winner.get(KnowledgeDocument, doc_id)
        await KnowledgeService(winner).record_indexed(winner_doc, "winning-file")
        assert stale_doc.vector_store_file_id is None

        await KnowledgeService(stale).record_indexed(stale_doc, "losing-file")

        assert stale_doc.vector_store_file_id == "winning-file"
        assert deleted == ["losing-file"]


@pytest.mark.parametrize("committed", [False, True])
async def test_failed_adoption_commit_never_deletes_a_durable_winner(
    committed_knowledge_document,
    monkeypatch,
    committed,
):
    doc_id, _ = committed_knowledge_document
    deleted = []

    async def remove(file_id):
        deleted.append(file_id)

    monkeypatch.setattr(type(get_knowledge_backend()), "delete_file", staticmethod(remove))
    async with async_session_maker() as db:
        doc = await db.get(KnowledgeDocument, doc_id)
        commit = db.commit
        failed = False

        async def fail_once():
            nonlocal failed
            if failed:
                await commit()
                return
            failed = True
            if committed:
                await commit()
            raise RuntimeError("lost commit acknowledgement")

        monkeypatch.setattr(db, "commit", fail_once)
        with pytest.raises(RuntimeError, match="lost commit acknowledgement"):
            await KnowledgeService(db).record_indexed(doc, "uploaded-file")

    async with async_session_maker() as db:
        stored = await db.get(KnowledgeDocument, doc_id)
        assert stored.vector_store_file_id == ("uploaded-file" if committed else None)
    assert deleted == ([] if committed else ["uploaded-file"])


async def test_process_knowledge_document_task_already_ready_is_skipped(
    db_session,
    test_user,
    create_knowledge_document,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY)
    await db_session.commit()

    result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "skipped"


async def test_process_knowledge_document_task_file_not_found(db_session, test_user, create_knowledge_document):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    doc.storage_key = "nonexistent/path/file.txt"
    await db_session.commit()

    result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.FAILED


async def test_process_knowledge_document_task_happy_path(
    db_session,
    test_user,
    create_knowledge_document,
    create_assistant,
    monkeypatch,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    original = "Осмотр — 2000 ₽. Приём по записи.".encode()
    normalized = "Осмотр — 2000 ₽; приём по записи."
    await save_file(doc.storage_key, original, "text/plain")
    await db_session.commit()
    backend = get_knowledge_backend()
    upload = AsyncMock(wraps=backend.upload_file)
    enqueue = AsyncMock()
    monkeypatch.setattr(type(backend), "upload_file", staticmethod(upload))
    monkeypatch.setattr("src.services.knowledge.normalize_knowledge_text", AsyncMock(return_value=normalized))
    monkeypatch.setattr(attach_documents_to_assistant_task, "kiq", enqueue)

    result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "success"
    await db_session.refresh(doc)
    assert doc.status is KnowledgeDocumentStatusEnum.READY
    file_id = doc.vector_store_file_id
    assert file_id is not None
    assert await get_file(doc.storage_key) == original
    upload.assert_awaited_once_with(doc.filename, normalized.encode(), "text/plain")
    enqueue.assert_awaited_once_with(str(assistant.id), [str(doc.id)])
    attached = await attach_documents_to_assistant_task(*enqueue.await_args.args)
    assert attached == {"status": "success", "attached": 1, "failed": 0, "skipped": 0}
    store_id = await db_session.scalar(select(Assistant.vector_store_id).where(Assistant.id == assistant.id))
    assert store_id is not None
    assert await backend.attached_file_ids(store_id) == {file_id}

    doc.status = KnowledgeDocumentStatusEnum.PROCESSING
    await db_session.commit()
    assert (await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id)))["status"] == "success"
    assert (await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id)))["status"] == "skipped"
    await db_session.refresh(doc)
    assert doc.status is KnowledgeDocumentStatusEnum.READY
    assert doc.vector_store_file_id == file_id
    assert upload.await_count == 1


async def test_a_document_deleted_mid_upload_takes_its_provider_file_with_it(
    db_session,
    test_user,
    create_knowledge_document,
    monkeypatch,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    doc_id, workspace_id = doc.id, test_user.workspace_id
    await save_file(doc.storage_key, b"payload", "text/plain")
    await db_session.commit()

    uploaded: list[str] = []
    deleted: list[str] = []
    backend = get_knowledge_backend()
    real_upload = backend.upload_file

    async def _upload_then_delete_the_row(filename, data, content_type):
        file_id = await real_upload(filename, data, content_type)
        uploaded.append(file_id)
        await db_session.delete(await db_session.get(KnowledgeDocument, doc_id))
        await db_session.commit()
        return file_id

    async def _record_delete(file_id):
        deleted.append(file_id)

    monkeypatch.setattr(type(backend), "upload_file", staticmethod(_upload_then_delete_the_row))
    monkeypatch.setattr(type(backend), "delete_file", staticmethod(_record_delete))
    monkeypatch.setattr(knowledge_task_module, "get_knowledge_backend", lambda: backend)
    monkeypatch.setattr("src.services.knowledge.get_knowledge_backend", lambda: backend)

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await process_knowledge_document_task(str(doc_id), str(workspace_id))

    assert result["status"] == "error"
    assert uploaded and deleted == uploaded


async def test_sync_knowledge_assistant_task_invalid_reason_returns_error(db_session, create_assistant):
    assistant = await create_assistant()
    result = await sync_knowledge_assistant_task(str(assistant.id), "this_is_not_a_reason")
    assert result["status"] == KnowledgeSyncStatusEnum.ERROR.value
    assert "Unknown sync reason" in result["message"]


async def test_sync_knowledge_assistant_task_force_purges_and_reindexes(
    db_session,
    create_assistant,
    create_knowledge_document,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    await save_file(doc.storage_key, b"some content for reindex", content_type="text/plain")
    service = KnowledgeService(db_session)
    file_id = await service.backend.upload_file(doc.filename, b"some content for reindex", doc.content_type)
    await service.record_indexed(doc, file_id)
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await service.link_document_to_assistant(assistant, doc)
    await db_session.commit()
    prior_store = assistant.vector_store_id
    assert prior_store is not None

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await sync_knowledge_assistant_task(str(assistant.id), "force")

    assert result["status"] == KnowledgeSyncStatusEnum.SUCCESS.value
    await db_session.refresh(assistant)
    assert assistant.vector_store_id != prior_store


async def test_sync_knowledge_assistant_task_mismatch_reattaches_missing_docs(
    db_session,
    create_assistant,
    create_knowledge_document,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    service = KnowledgeService(db_session)
    file_id = await service.backend.upload_file(doc.filename, b"content", doc.content_type)
    await service.record_indexed(doc, file_id)
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(
            assistant_id=assistant.id,
            knowledge_document_id=doc.id,
        )
    )
    await db_session.commit()
    assert assistant.vector_store_id is None

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await sync_knowledge_assistant_task(str(assistant.id), "sync_mismatch")

    assert result["status"] == KnowledgeSyncStatusEnum.SUCCESS.value
    assert result["processed"] == 1
    await db_session.refresh(assistant)
    assert assistant.vector_store_id is not None


async def test_process_knowledge_document_task_marks_failed_on_processing_error(
    db_session,
    test_user,
    create_knowledge_document,
    monkeypatch,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    await save_file(doc.storage_key, b"payload", "text/plain")
    await db_session.commit()

    async def _boom(filename, content_type, doc_id, file_data):
        raise RuntimeError("yandex exploded")

    monkeypatch.setattr(knowledge_task_module, "indexable_payload", _boom)

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    assert "yandex exploded" in result["message"]
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.FAILED
    assert doc.error_message and "yandex exploded" in doc.error_message


async def test_attach_documents_to_assistant_task_links_each_doc(
    db_session,
    create_assistant,
    create_knowledge_document,
):
    assistant = await create_assistant()
    doc1 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-1",
    )
    doc2 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-2",
    )
    await db_session.execute(
        assistant_knowledge_documents.insert(),
        [{"assistant_id": assistant.id, "knowledge_document_id": doc.id} for doc in [doc1, doc2]],
    )
    await db_session.commit()

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await attach_documents_to_assistant_task(str(assistant.id), [str(doc1.id), str(doc2.id)])

    assert result == {"status": "success", "attached": 2, "failed": 0, "skipped": 0}
    await db_session.refresh(assistant)
    assert assistant.vector_store_id is not None


async def test_attach_documents_to_assistant_task_returns_error_if_assistant_missing(db_session):
    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await attach_documents_to_assistant_task(str(uuid4()), [str(uuid4())])

    assert result == {"status": "error", "message": "Assistant not found"}


async def test_attach_documents_to_assistant_task_counts_failures_and_continues(
    db_session,
    create_assistant,
    create_knowledge_document,
    monkeypatch,
):
    assistant = await create_assistant()
    doc_good = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-good",
    )
    doc_bad = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-bad",
    )
    await db_session.execute(
        assistant_knowledge_documents.insert(),
        [{"assistant_id": assistant.id, "knowledge_document_id": doc.id} for doc in [doc_good, doc_bad]],
    )
    await db_session.commit()

    real_link = KnowledgeService.link_document_to_assistant

    async def _selective_fail(self, assistant_arg, doc_arg):
        if doc_arg.id == doc_bad.id:
            raise RuntimeError("attach failed for bad doc")
        return await real_link(self, assistant_arg, doc_arg)

    monkeypatch.setattr(KnowledgeService, "link_document_to_assistant", _selective_fail)

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await attach_documents_to_assistant_task(str(assistant.id), [str(doc_good.id), str(doc_bad.id)])

    assert result == {"status": "error", "attached": 1, "failed": 1, "skipped": 0}


async def test_attach_task_skips_stale_foreign_unready_and_duplicate_hints(
    db_session,
    create_assistant,
    create_knowledge_document,
    create_test_user,
    monkeypatch,
):
    assistant = await create_assistant()
    stale = await create_knowledge_document(vector_store_file_id="fve-stale")
    other = await create_test_user()
    foreign = await create_knowledge_document(owner=other, vector_store_file_id="fve-foreign")
    unready = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        vector_store_file_id="fve-processing",
    )
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=unready.id)
    )
    await db_session.commit()
    backend = get_knowledge_backend()
    attach, create_store = AsyncMock(), AsyncMock()
    monkeypatch.setattr(backend, "attach", attach)
    monkeypatch.setattr(backend, "create_store", create_store)
    monkeypatch.setattr("src.services.knowledge.get_knowledge_backend", lambda: backend)

    @asynccontextmanager
    async def scope():
        yield db_session

    with patch.object(knowledge_task_module, "db_context", scope):
        result = await attach_documents_to_assistant_task(
            str(assistant.id), [str(doc.id) for doc in [stale, stale, foreign, unready]] + [str(uuid4())]
        )
    assert result == {"status": "success", "attached": 0, "failed": 0, "skipped": 4}
    attach.assert_not_awaited()
    create_store.assert_not_awaited()


def vendor_calls_inside_a_session(source: str) -> list[str]:
    tree = ast.parse(source)
    task = next(
        n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "process_knowledge_document_task"
    )
    held = []
    for block in ast.walk(task):
        if not isinstance(block, ast.AsyncWith):
            continue
        if "db_context()" not in " ".join(ast.unparse(i.context_expr) for i in block.items):
            continue
        for node in ast.walk(block):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name in ("upload_file", "indexable_payload", "extract_off_loop", "normalize_knowledge_text"):
                held.append(f"line {node.lineno}: {name}")
    return held


def test_ingest_never_holds_a_connection_across_the_vendor_round_trip():
    source = Path(knowledge_task_module.__file__).read_text(encoding="utf-8")

    assert vendor_calls_inside_a_session(source) == []
