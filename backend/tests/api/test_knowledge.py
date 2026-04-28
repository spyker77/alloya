from unittest.mock import AsyncMock, patch
from uuid import uuid4

from src.enums.common import WorkspaceRoleEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.infrastructure.storage import save_file
from src.models.knowledge_document import KnowledgeDocument
from src.services.knowledge import KNOWLEDGE_CACHE_KEY, MAX_FILE_SIZE


async def test_list_documents_empty(test_client, auth_headers):
    response = await test_client.get("/knowledge", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []
    assert data["total"] == 0


async def test_upload_document_success(test_client, auth_headers):
    with patch("src.taskiq.tasks.knowledge.process_knowledge_document_task") as mock_task:
        mock_task.kiq = AsyncMock()

        pdf_content = b"%PDF-1.4\nTest PDF content"
        files = {"file": ("test.pdf", pdf_content, "application/pdf")}

        response = await test_client.post("/knowledge", files=files, headers=auth_headers)

        assert response.status_code == 201
        data = response.json()
        assert data["filename"] == "test.pdf"
        assert data["original_filename"] == "test.pdf"
        assert data["content_type"] == "application/pdf"
        assert data["status"] == "processing"
        mock_task.kiq.assert_called_once()


async def test_upload_document_unsupported_type(test_client, auth_headers):
    files = {"file": ("test.jpg", b"fake image data", "image/jpeg")}

    response = await test_client.post("/knowledge", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "Неподдерживаемый тип файла" in response.json()["error"]["message"]


async def test_upload_document_too_large(test_client, auth_headers):
    files = {"file": ("large.txt", b"a" * (MAX_FILE_SIZE + 1), "text/plain")}

    response = await test_client.post("/knowledge", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "слишком большой" in response.json()["error"]["message"]


async def test_upload_document_empty_file(test_client, auth_headers):
    files = {"file": ("empty.txt", b"", "text/plain")}

    response = await test_client.post("/knowledge", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "пуст" in response.json()["error"]["message"].lower()


async def test_upload_document_unauthenticated(test_client):
    files = {"file": ("test.txt", b"content", "text/plain")}

    response = await test_client.post("/knowledge", files=files)

    assert response.status_code == 401


async def test_upload_document_member_forbidden(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    files = {"file": ("test.txt", b"content", "text/plain")}

    response = await test_client.post("/knowledge", files=files, headers=member_headers)

    assert response.status_code == 403


async def test_sync_knowledge_queued(test_client, auth_headers):
    with patch("src.api.knowledge.sync_knowledge_workspace_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/knowledge/sync",
            json={"reason": "manual"},
            headers=auth_headers,
        )

        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "queued"
        assert data["reason"] == "manual"
        mock_task.kiq.assert_called_once()


async def test_sync_knowledge_force_reason(test_client, auth_headers):
    with patch("src.api.knowledge.sync_knowledge_workspace_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post("/knowledge/sync", json={"reason": "force"}, headers=auth_headers)

        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "queued"
        assert data["reason"] == "force"
        mock_task.kiq.assert_called_once()
        assert mock_task.kiq.call_args.args[1] == "force"


async def test_sync_knowledge_missing_reason_invalid(test_client, auth_headers):
    response = await test_client.post("/knowledge/sync", json={}, headers=auth_headers)

    assert response.status_code == 422


async def test_sync_knowledge_member_forbidden(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)

    response = await test_client.post("/knowledge/sync", json={"reason": "force"}, headers=member_headers)

    assert response.status_code == 403


async def test_delete_document_not_found(test_client, auth_headers):
    fake_id = str(uuid4())

    response = await test_client.delete(f"/knowledge/{fake_id}", headers=auth_headers)

    assert response.status_code == 404


async def test_delete_document_clears_cache(
    test_client, auth_headers, create_knowledge_document, test_user, redis_client
):
    doc = await create_knowledge_document(status=KnowledgeDocumentStatusEnum.READY)
    cache_key = KNOWLEDGE_CACHE_KEY.format(workspace_id=test_user.workspace_id)
    await redis_client.set(cache_key, "1")

    response = await test_client.delete(f"/knowledge/{doc.id}", headers=auth_headers)

    assert response.status_code == 204
    assert await redis_client.get(cache_key) is None


async def test_delete_document_member_forbidden(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    fake_id = str(uuid4())

    response = await test_client.delete(f"/knowledge/{fake_id}", headers=member_headers)

    assert response.status_code == 403


async def test_get_document_success(test_client, auth_headers, db_session, test_user):
    # Create a document directly in the database.
    doc = KnowledgeDocument(
        filename="test.pdf",
        original_filename="test.pdf",
        content_type="application/pdf",
        file_size=1024,
        storage_key="knowledge/test/test.pdf",
        chunk_count=5,
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

    response = await test_client.get(f"/knowledge/{doc.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(doc.id)
    assert data["filename"] == "test.pdf"
    assert data["status"] == "ready"


async def test_get_document_not_found(test_client, auth_headers):
    fake_id = str(uuid4())

    response = await test_client.get(f"/knowledge/{fake_id}", headers=auth_headers)

    assert response.status_code == 404


async def test_download_document_success(test_client, auth_headers, db_session, test_user):
    doc = KnowledgeDocument(
        filename="download-test.pdf",
        original_filename="download-test.pdf",
        content_type="application/pdf",
        file_size=512,
        storage_key=f"knowledge/{test_user.workspace_id}/download-test.pdf",
        chunk_count=1,
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

    # Put a real file in storage so get_file_url returns a presigned URL.
    await save_file(doc.storage_key, b"pdf-content", content_type="application/pdf")

    response = await test_client.get(f"/knowledge/{doc.id}/download", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "url" in data
    assert doc.storage_key in data["url"]


async def test_download_document_not_found(test_client, auth_headers):
    response = await test_client.get(f"/knowledge/{uuid4()}/download", headers=auth_headers)

    assert response.status_code == 404
    assert "не найден" in response.json()["error"]["message"].lower()
