from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pymupdf

from src.enums.knowledge import (
    KnowledgeDocumentStatusEnum,
    KnowledgeSyncReasonEnum,
    KnowledgeSyncStatusEnum,
)
from src.infrastructure.db import db_context
from src.infrastructure.storage import save_file
from src.schemas.knowledge import KnowledgeReindexResult
from src.services.document_extraction import ExtractionResult
from src.services.knowledge import KnowledgeService
from src.taskiq.tasks.knowledge import process_knowledge_document_task, sync_knowledge_workspace_task


async def test_process_knowledge_document_task_already_processed(db_session, test_user, create_knowledge_document):
    # Create document already in "ready" state.
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=5)
    await db_session.commit()

    result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "skipped"
    assert "ready" in result["message"]


async def test_process_knowledge_document_task_file_not_found(db_session, test_user, create_knowledge_document):
    # Create document without uploading file.
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)
    doc.storage_key = "nonexistent/path/file.txt"
    await db_session.commit()

    result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    assert "не найден в хранилище" in result["message"]

    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.FAILED


async def test_process_knowledge_document_task_pdf(
    db_session,
    test_user,
    create_knowledge_document,
    mock_openai_client,
):
    # `parents[1]` is `tests/` — where the PDF fixture lives.
    pdf_path = Path(__file__).resolve().parents[1] / "test-text.pdf"
    pdf_bytes = pdf_path.read_bytes()
    doc = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        chunk_count=0,
        content_type="application/pdf",
        filename="test-text.pdf",
        storage_key=f"knowledge/{test_user.workspace_id}/test-text.pdf",
    )
    await save_file(doc.storage_key, pdf_bytes, content_type="application/pdf")
    await db_session.commit()

    # Override mock to return embeddings matching input count (PDF produces many chunks).
    async def mock_create(**kwargs):
        input_texts = kwargs["input"]
        usage = type("usage", (), {"prompt_tokens": len(input_texts) * 10})()
        return type(
            "obj", (), {"data": [type("obj", (), {"embedding": [0.1] * 1536})() for _ in input_texts], "usage": usage}
        )()

    mock_openai_client.embeddings.create = mock_create

    # Mock Mistral OCR to avoid needing API key in tests.
    async def mock_extract(data, content_type="application/pdf"):
        doc_pdf = pymupdf.open(stream=data, filetype="pdf")
        pages = [page.get_text() for page in doc_pdf]
        return ExtractionResult(
            text="\n\n".join(pages),
            pages=len(pages),
            provider="mistral-ocr-latest",
            cost_per_page=0.002,
        )

    with patch("src.services.knowledge.extract_mistral_ocr", side_effect=mock_extract):
        result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "success"
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.READY
    assert doc.chunk_count > 0

    service = KnowledgeService(db_session)
    collection = await service.qdrant.get_collection(f"workspace_{test_user.workspace_id}")
    points_count = getattr(collection, "points_count", 0) or 0
    assert points_count >= doc.chunk_count


async def test_sync_knowledge_workspace_task_force_reason(db_session, test_user, create_knowledge_document):
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=2)
    await db_session.commit()

    with patch(
        "src.services.knowledge.KnowledgeService.reindex_workspace_documents",
        new_callable=AsyncMock,
    ) as mock_reindex:
        mock_reindex.return_value = KnowledgeReindexResult(
            status=KnowledgeSyncStatusEnum.SUCCESS,
            processed=1,
            failed=0,
            reason=KnowledgeSyncReasonEnum.FORCE,
        )
        result = await sync_knowledge_workspace_task(str(test_user.workspace_id), "force")

    mock_reindex.assert_awaited_once()
    args, _ = mock_reindex.call_args
    assert args[1] == KnowledgeSyncReasonEnum.FORCE
    assert result["status"] == "success"


async def test_sync_knowledge_workspace_task_missing_only(db_session, test_user, create_knowledge_document):
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=1)
    await db_session.commit()

    with patch("src.taskiq.tasks.knowledge.KnowledgeService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.qdrant.get_collection = AsyncMock(return_value=MagicMock())
        mock_service.reindex_missing_documents = AsyncMock(
            return_value=KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SKIPPED,
                processed=0,
                failed=0,
                reason=KnowledgeSyncReasonEnum.MANUAL,
            )
        )
        mock_service_class.return_value = mock_service

        result = await sync_knowledge_workspace_task(str(test_user.workspace_id), "manual")

    mock_service.reindex_missing_documents.assert_awaited_once()
    assert result["status"] == KnowledgeSyncStatusEnum.SKIPPED.value


async def test_sync_knowledge_workspace_task_invalid_reason(db_session, test_user, create_knowledge_document):
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=1)
    await db_session.commit()

    result = await sync_knowledge_workspace_task(str(test_user.workspace_id), "invalid_reason")

    assert result["status"] == "error"
    assert "Unknown sync reason" in result["message"]


async def test_process_knowledge_document_task_processing_error(
    db_session,
    test_user,
    create_knowledge_document,
    mock_openai_client,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)
    await save_file(doc.storage_key, b"Test content", content_type="text/plain")
    await db_session.commit()

    with patch("src.services.knowledge.get_qdrant_client") as mock_qdrant:
        mock_client = MagicMock()
        mock_client.get_collections = AsyncMock(side_effect=Exception("Qdrant connection error"))
        mock_qdrant.return_value = mock_client

        result = await process_knowledge_document_task(str(doc.id), str(test_user.workspace_id))

    assert result["status"] == "error"
    assert "Qdrant connection error" in result["message"]

    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.FAILED
    assert "Qdrant connection error" in doc.error_message


async def test_sync_knowledge_workspace_task_collection_missing(db_session, test_user, create_knowledge_document):
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=2)
    await db_session.commit()

    with patch("src.taskiq.tasks.knowledge.KnowledgeService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.qdrant.get_collection = AsyncMock(side_effect=Exception("Collection not found"))
        mock_service.reindex_workspace_documents = AsyncMock(
            return_value=KnowledgeReindexResult(
                status=KnowledgeSyncStatusEnum.SUCCESS,
                processed=1,
                failed=0,
                reason=KnowledgeSyncReasonEnum.COLLECTION_MISSING,
            )
        )
        mock_service_class.return_value = mock_service

        result = await sync_knowledge_workspace_task(str(test_user.workspace_id), "manual")

    mock_service.reindex_workspace_documents.assert_awaited_once()
    args, _ = mock_service.reindex_workspace_documents.call_args
    assert args[1] == KnowledgeSyncReasonEnum.COLLECTION_MISSING
    assert result["status"] == "success"


async def test_sync_knowledge_workspace_task_collection_other_error(db_session, test_user, create_knowledge_document):
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=1)
    await db_session.commit()

    with patch("src.taskiq.tasks.knowledge.KnowledgeService") as mock_service_class:
        mock_service = MagicMock()
        mock_service.qdrant.get_collection = AsyncMock(side_effect=Exception("Connection refused"))
        mock_service_class.return_value = mock_service

        result = await sync_knowledge_workspace_task(str(test_user.workspace_id), "manual")

    assert result["status"] == KnowledgeSyncStatusEnum.ERROR.value
    assert "Connection refused" in result["message"]


async def test_process_knowledge_document_task_db_error_in_error_handler(
    db_session,
    test_user,
    create_knowledge_document,
    caplog,
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)
    await save_file(doc.storage_key, b"Test content", content_type="text/plain")
    await db_session.commit()

    doc_id = str(doc.id)
    ws_id = str(test_user.workspace_id)

    # Phase 1 uses the real db_context (loads doc successfully).
    # Phase 2 fails due to Qdrant error, then the error-recovery Phase also fails.

    real_db_context = db_context
    call_count = 0

    @asynccontextmanager
    async def mock_db_ctx():
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            # Phase 1 + 1c: use real db_context so doc loads successfully.
            async with real_db_context() as session:
                yield session
        else:
            # Error-recovery phase: simulate DB failure.
            raise Exception("DB is down")

    with (
        patch("src.services.knowledge.get_qdrant_client") as mock_qdrant,
        patch("src.taskiq.tasks.knowledge.db_context", mock_db_ctx),
    ):
        # Make the main processing fail.
        mock_client = MagicMock()
        mock_client.get_collections = AsyncMock(side_effect=Exception("Qdrant connection error"))
        mock_qdrant.return_value = mock_client

        result = await process_knowledge_document_task(doc_id, ws_id)

    assert result["status"] == "error"
    assert "Failed to update document status" in caplog.text
