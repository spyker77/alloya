import ast
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import src.taskiq.tasks.knowledge as knowledge_task_module
from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSyncStatusEnum
from src.infrastructure.storage import save_file
from src.models.assistant import assistant_knowledge_documents
from src.services.knowledge import KnowledgeService
from src.taskiq.tasks.knowledge import (
    attach_documents_to_assistant_task,
    process_knowledge_document_task,
    sync_knowledge_assistant_task,
)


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


async def test_process_knowledge_document_task_happy_path(db_session, test_user, create_knowledge_document):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING)
    await save_file(doc.storage_key, b"hello world contents", "text/plain")
    await db_session.commit()

    # task opens its own db_context — point that to the test session.
    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "success"
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.READY
    assert doc.vector_store_file_id is not None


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
    # Wire up an assistant with one ready+attached doc.
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    await save_file(doc.storage_key, b"some content for reindex", content_type="text/plain")
    service = KnowledgeService(db_session)
    await service.process_document(doc, b"some content for reindex")
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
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
    # New store id post-purge
    await db_session.refresh(assistant)
    assert assistant.vector_store_id != prior_store


async def test_sync_knowledge_assistant_task_mismatch_reattaches_missing_docs(
    db_session,
    create_assistant,
    create_knowledge_document,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, content_type="text/plain")
    service = KnowledgeService(db_session)
    await service.process_document(doc, b"content")
    assistant = await create_assistant()
    # Link in M2M without triggering link_document_to_assistant — simulates drift.
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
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
    # Covers the exception branch: doc gets FAILED + error_message + LiveDocumentFailedEvent.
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
    # Happy path: task iterates doc_ids and links each one. Counts success/fail.
    assistant = await create_assistant()
    doc1 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-1",
    )
    doc2 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-2",
    )
    await db_session.commit()

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await attach_documents_to_assistant_task(str(assistant.id), [str(doc1.id), str(doc2.id)])

    assert result == {"status": "success", "attached": 2, "failed": 0}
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
    # One doc raises during link, the other succeeds — counter reflects both.
    assistant = await create_assistant()
    doc_good = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-good",
    )
    doc_bad = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        vector_store_file_id="file-fake-bad",
    )
    await db_session.commit()

    real_link = KnowledgeService.link_document_to_assistant

    async def _selective_fail(self, assistant_arg, doc_arg):
        if doc_arg.id == doc_bad.id:
            raise RuntimeError("attach failed for bad doc")
        await real_link(self, assistant_arg, doc_arg)

    monkeypatch.setattr(KnowledgeService, "link_document_to_assistant", _selective_fail)

    @asynccontextmanager
    async def _scope():
        yield db_session

    with patch("src.taskiq.tasks.knowledge.db_context", side_effect=_scope):
        result = await attach_documents_to_assistant_task(str(assistant.id), [str(doc_good.id), str(doc_bad.id)])

    assert result == {"status": "success", "attached": 1, "failed": 1}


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
