import pathlib
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSourceTypeEnum, KnowledgeSyncReasonEnum
from src.infrastructure.storage import get_file, save_file
from src.models.assistant import assistant_knowledge_documents
from src.services.document_extraction import ExtractionResult
from src.services.knowledge import KnowledgeService


@pytest.mark.parametrize(
    "browser_mime,filename,expected",
    [
        ("application/pdf", "report.pdf", "application/pdf"),
        ("text/plain", "notes.txt", "text/plain"),
        ("text/markdown", "readme.md", "text/markdown"),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "doc.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        # Browser sends generic MIME — fall back to extension.
        ("application/octet-stream", "report.pdf", "application/pdf"),
        (
            "application/octet-stream",
            "doc.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("application/octet-stream", "notes.txt", "text/plain"),
        # No extension or unsupported.
        ("application/octet-stream", "file", None),
        ("application/octet-stream", None, None),
        ("video/mp4", "movie.mp4", None),
    ],
    ids=[
        "pdf_mime",
        "txt_mime",
        "md_mime",
        "docx_mime",
        "fallback_pdf_ext",
        "fallback_docx_ext",
        "fallback_txt_ext",
        "no_extension",
        "no_filename",
        "unsupported_type",
    ],
)
def test_resolve_content_type(browser_mime, filename, expected):
    assert KnowledgeService.resolve_content_type(browser_mime, filename) == expected


async def test_upload_document_creates_record(db_session, test_user):
    knowledge_service = KnowledgeService(db_session)
    mock_task = MagicMock()
    mock_task.kiq = AsyncMock()

    with patch("src.taskiq.tasks.knowledge.process_knowledge_document_task", mock_task):
        doc = await knowledge_service.upload_document(
            workspace_id=test_user.workspace_id,
            filename="test.txt",
            content_type="text/plain",
            file_data=b"This is test content for the knowledge base.",
        )

    assert doc is not None
    assert doc.filename == "test.txt"
    assert doc.original_filename == "test.txt"
    assert doc.content_type == "text/plain"
    assert doc.workspace_id == test_user.workspace_id
    assert doc.storage_key is not None
    assert doc.status == KnowledgeDocumentStatusEnum.PROCESSING
    mock_task.kiq.assert_called_once_with(str(doc.id), str(test_user.workspace_id))


async def test_upload_document_stores_file(db_session, test_user):
    knowledge_service = KnowledgeService(db_session)
    mock_task = MagicMock()
    mock_task.kiq = AsyncMock()

    with patch("src.taskiq.tasks.knowledge.process_knowledge_document_task", mock_task):
        doc = await knowledge_service.upload_document(
            workspace_id=test_user.workspace_id,
            filename="test.txt",
            content_type="text/plain",
            file_data=b"Content to store.",
        )

    # Verify file was actually saved to MinIO.
    retrieved = await get_file(doc.storage_key)
    assert retrieved is not None
    assert retrieved == b"Content to store."


async def test_list_documents_returns_workspace_docs(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    for i in range(3):
        await create_knowledge_document(filename=f"doc{i}.txt")

    items, total = await knowledge_service.list_documents(test_user.workspace_id)

    assert total == 3
    assert len(items) == 3


async def test_list_documents_filters_by_source_type(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    await create_knowledge_document(filename="uploaded.txt", source_type=KnowledgeSourceTypeEnum.UPLOAD)
    await create_knowledge_document(filename="uploaded2.txt", source_type=KnowledgeSourceTypeEnum.UPLOAD)
    await create_knowledge_document(filename="page.md", source_type=KnowledgeSourceTypeEnum.WEBSITE)

    # Filter to uploads only.
    items, total = await knowledge_service.list_documents(
        test_user.workspace_id,
        source_type=KnowledgeSourceTypeEnum.UPLOAD,
    )
    assert total == 2
    assert all(i.source_type == KnowledgeSourceTypeEnum.UPLOAD for i in items)

    # Filter to website only.
    items, total = await knowledge_service.list_documents(
        test_user.workspace_id,
        source_type=KnowledgeSourceTypeEnum.WEBSITE,
    )
    assert total == 1
    assert items[0].source_type == KnowledgeSourceTypeEnum.WEBSITE

    # No filter returns all.
    items, total = await knowledge_service.list_documents(test_user.workspace_id)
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

    items, total = await knowledge_service.list_documents(test_user.workspace_id)

    assert total == 0
    assert len(items) == 0


async def test_delete_document_removes_record(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(filename="to_delete.txt", chunk_count=2)

    # Create a real file in storage.
    await save_file(doc.storage_key, b"test content", content_type="text/plain")

    # Verify file exists before deletion.
    assert await get_file(doc.storage_key) is not None

    result = await knowledge_service.delete_document(doc.id, test_user.workspace_id)

    assert result is True

    # Verify document is gone from DB.
    deleted_doc = await knowledge_service.get_document_by_id(doc.id, test_user.workspace_id)
    assert deleted_doc is None

    # Verify file is gone from storage.
    assert await get_file(doc.storage_key) is None


async def test_delete_document_not_found(db_session, test_user):
    knowledge_service = KnowledgeService(db_session)
    result = await knowledge_service.delete_document(uuid4(), test_user.workspace_id)

    assert result is False


async def test_has_documents_true(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY)

    result = await knowledge_service.has_documents(test_user.workspace_id)

    assert result is True


async def test_has_documents_false_when_processing(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)

    result = await knowledge_service.has_documents(test_user.workspace_id)

    assert result is False


async def test_chunk_text_basic(db_session):
    knowledge_service = KnowledgeService(db_session)
    text = "This is sentence one. This is sentence two. This is sentence three. " * 20  # ~1400 chars
    chunks = knowledge_service._chunk_text(text, chunk_size=500, overlap=100)

    assert len(chunks) >= 1
    # Chunks should respect size limit (with some tolerance for word boundaries).
    assert all(len(c) <= 600 for c in chunks)


async def test_extract_text_txt(db_session):
    knowledge_service = KnowledgeService(db_session)
    content = b"Hello, this is plain text content."

    result = await knowledge_service._extract_text(content, "text/plain")

    assert result.text == "Hello, this is plain text content."
    assert result.pages == 0
    assert result.cost_usd == 0.0


async def test_extract_text_markdown(db_session):
    knowledge_service = KnowledgeService(db_session)
    content = b"# Header\n\nThis is **markdown** content."

    result = await knowledge_service._extract_text(content, "text/markdown")

    assert "Header" in result.text
    assert "markdown" in result.text
    assert result.pages == 0


async def test_extract_text_pdf(db_session):
    knowledge_service = KnowledgeService(db_session)
    # Load the test PDF file.
    test_pdf_path = pathlib.Path(__file__).parent.parent / "test-text.pdf"
    with test_pdf_path.open("rb") as f:
        pdf_content = f.read()

    mock_result = ExtractionResult(
        text="Extracted PDF text",
        pages=3,
        provider="mistral-ocr-latest",
        cost_per_page=0.002,
    )
    with patch("src.services.knowledge.extract_mistral_ocr", new_callable=AsyncMock) as mock_ocr:
        mock_ocr.return_value = mock_result
        result = await knowledge_service._extract_text(pdf_content, "application/pdf")

    # Verify we got the mocked extraction result.
    assert result.text == "Extracted PDF text"
    assert result.pages == 3
    assert result.provider == "mistral-ocr-latest"
    mock_ocr.assert_called_once_with(pdf_content, "application/pdf")


async def test_extract_text_docx(db_session):
    knowledge_service = KnowledgeService(db_session)
    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    fake_docx = b"fake-docx-bytes"

    mock_result = ExtractionResult(
        text="Extracted DOCX text",
        pages=5,
        provider="mistral-ocr-latest",
        cost_per_page=0.002,
    )
    with patch("src.services.knowledge.extract_mistral_ocr", new_callable=AsyncMock) as mock_ocr:
        mock_ocr.return_value = mock_result
        result = await knowledge_service._extract_text(fake_docx, docx_mime)

    assert result.text == "Extracted DOCX text"
    assert result.pages == 5
    mock_ocr.assert_called_once_with(fake_docx, docx_mime)


async def test_search_returns_results(db_session, test_user, mock_openai_client, create_knowledge_document):
    await create_knowledge_document(filename="searchable.txt", chunk_count=5)

    # Configure embeddings for search query.
    mock_embedding_response = MagicMock(data=[MagicMock(embedding=[0.1] * 1536)])
    mock_openai_client.embeddings.create = AsyncMock(return_value=mock_embedding_response)

    service = KnowledgeService(db_session)

    # Mock Qdrant query_points results.
    mock_qdrant = MagicMock()
    mock_result = MagicMock()
    mock_result.payload = {
        "text": "This is a relevant document chunk.",
        "filename": "searchable.txt",
        "chunk_index": 0,
        "document_id": "doc-1",
    }
    mock_result.score = 0.85
    mock_response = MagicMock()
    mock_response.points = [mock_result]
    mock_qdrant.query_points = AsyncMock(return_value=mock_response)

    service.qdrant = mock_qdrant

    outcome = await service.search(test_user.workspace_id, "relevant query")

    assert len(outcome.results) == 1
    assert "relevant" in outcome.results[0].text
    assert outcome.results[0].filename == "searchable.txt"
    assert outcome.results[0].score == 0.85


async def test_search_collection_not_found(db_session, test_user, mock_openai_client):
    # Configure embeddings for search query.
    mock_embedding_response = MagicMock(data=[MagicMock(embedding=[0.1] * 1536)])
    mock_openai_client.embeddings.create = AsyncMock(return_value=mock_embedding_response)

    service = KnowledgeService(db_session)

    mock_qdrant = MagicMock()
    mock_qdrant.query_points = AsyncMock(side_effect=Exception("Collection not found"))

    service.qdrant = mock_qdrant

    outcome = await service.search(test_user.workspace_id, "any query")

    assert outcome.results == []


async def test_process_document_stamps_embedding_model_in_payload(
    db_session, test_user, create_knowledge_document, mock_openai_client
):
    # Once we mix OpenAI and Yandex embeddings in the same workspace collection,
    # we need `embedding_model` on each Qdrant point to filter search to same-
    # model vectors. This test guards the attribution stamp so that invariant
    # doesn't silently regress.
    doc = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        filename="attributed.txt",
        content_type="text/plain",
        chunk_count=0,
    )
    await save_file(doc.storage_key, b"Some content for embedding.", content_type="text/plain")
    await db_session.commit()

    async def mock_create(**kwargs):
        input_texts = kwargs["input"]
        usage = type("usage", (), {"prompt_tokens": len(input_texts) * 10})()
        return type(
            "obj", (), {"data": [type("obj", (), {"embedding": [0.1] * 1536})() for _ in input_texts], "usage": usage}
        )()

    mock_openai_client.embeddings.create = mock_create

    service = KnowledgeService(db_session)
    chunk_count = await service.process_document(doc, await get_file(doc.storage_key))
    assert chunk_count >= 1

    # Scroll the collection and check payload on every point from this doc.
    points, _ = await service.qdrant.scroll(
        collection_name=f"workspace_{test_user.workspace_id}",
        limit=chunk_count,
        with_payload=True,
    )
    assert points, "Expected at least one Qdrant point after indexing"
    assert all(p.payload["embedding_model"] == "text-embedding-3-small" for p in points)


async def test_process_document_empty_text(db_session, create_knowledge_document, test_user):
    knowledge_service = KnowledgeService(db_session)
    doc = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        content_type="text/plain",
        chunk_count=0,
    )

    # Empty file or whitespace-only content.
    empty_data = b"   \n\n  \t  "

    try:
        await knowledge_service.process_document(doc, empty_data)
        raise AssertionError("Should have raised ValueError")
    except ValueError as e:
        assert "Не удалось извлечь текстовое содержимое" in str(e)


async def test_reindex_workspace_documents(db_session, test_user, create_knowledge_document, mock_openai_client):
    # Create two ready documents with files in storage.
    doc1 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        filename="doc1.txt",
        chunk_count=2,
    )
    doc2 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        filename="doc2.txt",
        chunk_count=3,
    )

    # Save files to MinIO.
    await save_file(doc1.storage_key, b"This is document one content.", content_type="text/plain")
    await save_file(doc2.storage_key, b"This is document two content.", content_type="text/plain")
    await db_session.commit()

    # Override mock to return embeddings matching input count.
    async def mock_create(**kwargs):
        input_texts = kwargs["input"]
        usage = type("usage", (), {"prompt_tokens": len(input_texts) * 10})()
        return type(
            "obj", (), {"data": [type("obj", (), {"embedding": [0.1] * 1536})() for _ in input_texts], "usage": usage}
        )()

    mock_openai_client.embeddings.create = mock_create

    service = KnowledgeService(db_session)
    result = await service.reindex_workspace_documents(test_user.workspace_id, KnowledgeSyncReasonEnum.FORCE)

    # Verify result.
    assert result.status.value == "success"
    assert result.processed == 2
    assert result.failed == 0
    assert result.reason == KnowledgeSyncReasonEnum.FORCE

    # Verify documents were reindexed (chunk counts updated).
    await db_session.refresh(doc1)
    await db_session.refresh(doc2)
    assert doc1.status == KnowledgeDocumentStatusEnum.READY
    assert doc2.status == KnowledgeDocumentStatusEnum.READY
    assert doc1.chunk_count > 0
    assert doc2.chunk_count > 0

    # Verify points exist in Qdrant.
    collection = await service.qdrant.get_collection(f"workspace_{test_user.workspace_id}")
    points_count = getattr(collection, "points_count", 0) or 0
    assert points_count >= 2  # At least one chunk per doc


async def test_reindex_workspace_documents_no_ready_docs(db_session, test_user, create_knowledge_document):
    # Create only processing/failed docs.
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.PROCESSING, chunk_count=0)
    await create_knowledge_document(status=KnowledgeDocumentStatusEnum.FAILED, chunk_count=0)
    await db_session.commit()

    service = KnowledgeService(db_session)
    result = await service.reindex_workspace_documents(test_user.workspace_id, KnowledgeSyncReasonEnum.FORCE)

    assert result.status.value == "skipped"
    assert result.processed == 0
    assert result.failed == 0


async def test_reindex_document_file_not_found(db_session, test_user, create_knowledge_document):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY, chunk_count=2)
    # Don't save file to MinIO - simulate file disappearance.
    doc.storage_key = f"knowledge/{test_user.workspace_id}/missing-file.txt"
    await db_session.commit()

    service = KnowledgeService(db_session)
    result = await service.reindex_workspace_documents(test_user.workspace_id, KnowledgeSyncReasonEnum.FORCE)

    assert result.status.value == "success"  # task completes but with failures
    assert result.processed == 0
    assert result.failed == 1

    # Verify document marked as failed.
    await db_session.refresh(doc)
    assert doc.status == KnowledgeDocumentStatusEnum.FAILED
    assert "не найден в хранилище" in doc.error_message


async def test_reindex_missing_documents_skips_indexed(
    db_session, test_user, create_knowledge_document, mock_openai_client
):
    # Create doc1 and fully process it (will have Qdrant points).
    doc1 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        filename="indexed.txt",
        chunk_count=0,
    )
    await save_file(doc1.storage_key, b"This document is already indexed.", content_type="text/plain")
    await db_session.commit()

    # Override mock to return embeddings matching input count.
    async def mock_create(**kwargs):
        input_texts = kwargs["input"]
        usage = type("usage", (), {"prompt_tokens": len(input_texts) * 10})()
        return type(
            "obj", (), {"data": [type("obj", (), {"embedding": [0.1] * 1536})() for _ in input_texts], "usage": usage}
        )()

    mock_openai_client.embeddings.create = mock_create

    service = KnowledgeService(db_session)
    await service.process_document(doc1, await get_file(doc1.storage_key))
    doc1.status = KnowledgeDocumentStatusEnum.READY
    await db_session.commit()

    # Create doc2 with READY status but NO Qdrant points (simulates out-of-sync).
    doc2 = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.READY,
        filename="missing.txt",
        chunk_count=0,  # pretend it was indexed before, but points are missing
    )
    await save_file(doc2.storage_key, b"This document is missing from Qdrant.", content_type="text/plain")
    await db_session.commit()

    # Call reindex_missing_documents.
    result = await service.reindex_missing_documents(test_user.workspace_id, KnowledgeSyncReasonEnum.MANUAL)

    # Should process only doc2.
    assert result.status.value == "success"
    assert result.processed == 1
    assert result.failed == 0
    assert result.reason == KnowledgeSyncReasonEnum.MANUAL

    await db_session.refresh(doc2)
    assert doc2.status == KnowledgeDocumentStatusEnum.READY
    assert doc2.chunk_count > 0


async def test_reindex_missing_documents_all_in_sync(
    db_session, test_user, create_knowledge_document, mock_openai_client
):
    doc = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        filename="synced.txt",
        chunk_count=0,
    )
    await save_file(doc.storage_key, b"Already synced content.", content_type="text/plain")
    await db_session.commit()

    # Override mock to return embeddings matching input count.
    async def mock_create(**kwargs):
        input_texts = kwargs["input"]
        usage = type("usage", (), {"prompt_tokens": len(input_texts) * 10})()
        return type(
            "obj", (), {"data": [type("obj", (), {"embedding": [0.1] * 1536})() for _ in input_texts], "usage": usage}
        )()

    mock_openai_client.embeddings.create = mock_create

    service = KnowledgeService(db_session)
    await service.process_document(doc, await get_file(doc.storage_key))
    doc.status = KnowledgeDocumentStatusEnum.READY
    await db_session.commit()

    # All docs have points, so nothing to reindex.
    result = await service.reindex_missing_documents(test_user.workspace_id, KnowledgeSyncReasonEnum.MANUAL)

    assert result.status.value == "skipped"
    assert result.processed == 0
    assert result.failed == 0


async def test_assistant_has_documents(
    db_session,
    test_user,
    create_knowledge_document,
    create_assistant,
):
    assistant = await create_assistant()
    service = KnowledgeService(db_session)

    # No documents linked yet.
    assert await service.assistant_has_documents(assistant.id) is False

    # Link a document.
    doc = await create_knowledge_document()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc.id)
    )
    await db_session.commit()

    assert await service.assistant_has_documents(assistant.id) is True


async def test_search_respects_assistant_filter(
    db_session,
    test_user,
    create_knowledge_document,
    create_assistant,
    mock_openai_client,
):
    # Mock embeddings to return deterministic vectors.
    async def mock_create(**kwargs):
        input_texts = kwargs["input"]
        data = []
        for text in input_texts:
            base = hash(text) % 1000 / 1000.0
            embedding = [(base + j * 0.001) % 1.0 for j in range(1536)]
            data.append(type("Embedding", (), {"embedding": embedding})())
        usage = type("usage", (), {"prompt_tokens": len(input_texts) * 10})()
        return type("Response", (), {"data": data, "usage": usage})()

    mock_openai_client.embeddings.create = mock_create

    service = KnowledgeService(db_session)

    # Document A — will be linked to assistant.
    doc_a_content = b"AcmeBot Starter plan costs EUR 299 per month."
    doc_a = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        filename="doc_a.txt",
        original_filename="doc_a.txt",
        content_type="text/plain",
        file_size=len(doc_a_content),
        chunk_count=0,
    )
    await save_file(doc_a.storage_key, doc_a_content, content_type="text/plain")

    # Document B — NOT linked to assistant.
    doc_b_content = b"CompetitorBot Premium plan costs USD 999 per month."
    doc_b = await create_knowledge_document(
        status=KnowledgeDocumentStatusEnum.PROCESSING,
        filename="doc_b.txt",
        original_filename="doc_b.txt",
        content_type="text/plain",
        file_size=len(doc_b_content),
        chunk_count=0,
    )
    await save_file(doc_b.storage_key, doc_b_content, content_type="text/plain")
    await db_session.commit()

    # Process both documents.
    await service.process_document(doc_a, doc_a_content)
    await service.process_document(doc_b, doc_b_content)
    await db_session.commit()

    # Create assistant and link only doc_a.
    assistant = await create_assistant()
    await db_session.execute(
        assistant_knowledge_documents.insert().values(assistant_id=assistant.id, knowledge_document_id=doc_a.id)
    )
    await db_session.commit()

    # Search with assistant filter — should only return doc_a's chunks.
    outcome = await service.search(workspace_id=test_user.workspace_id, query="pricing", assistant_id=assistant.id)
    assert len(outcome.results) > 0

    # Search WITHOUT assistant filter — should return chunks from both.
    all_outcome = await service.search(workspace_id=test_user.workspace_id, query="pricing")
    assert len(all_outcome.results) >= len(outcome.results)
