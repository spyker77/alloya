from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from src.api.assistants import router as assistants_router
from src.api.knowledge import router as knowledge_router
from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.infrastructure.storage import get_storage, save_file
from src.middleware import setup_exception_handlers
from src.models.knowledge_document import KnowledgeDocument
from src.security.auth import EMAIL_NOT_VERIFIED, ActiveWorkspace, require_workspace_admin, require_workspace_member
from src.services.api_key import APIKeyService
from src.services.assistant import AssistantService, get_assistant_service
from src.services.knowledge import MAX_FILE_SIZE, KnowledgeDeletionError, KnowledgeService, get_knowledge_service
from src.services.user import UserService


async def test_list_documents_empty(test_client, auth_headers):
    response = await test_client.get("/knowledge", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []
    assert data["total"] == 0


@pytest.mark.parametrize("use_api_key", [False, True], ids=["session", "workspace-key"])
async def test_upload_requires_verified_admin(test_client, db_session, create_test_user, auth_headers_for, use_api_key):
    admin = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN, email_verified=False)
    if use_api_key:
        _, key = await APIKeyService(db_session).create_api_key(
            admin.workspace_id,
            "Knowledge",
            admin.user.id,
            role=WorkspaceRoleEnum.ADMIN,
        )
        headers = {"X-API-Key": key}
    else:
        headers = auth_headers_for(admin)
    files = {"file": ("test.pdf", b"%PDF-1.4\nTest PDF content", "application/pdf")}

    with patch("src.api.knowledge.process_knowledge_document_task.kiq", new_callable=AsyncMock) as enqueue:
        refused = await test_client.post("/knowledge", files=files, headers=headers)
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == EMAIL_NOT_VERIFIED
        listing = await test_client.get("/knowledge", headers=headers)
        assert listing.status_code == 200
        assert listing.json()["total"] == 0
        async with get_storage() as storage:
            objects = await storage.list_objects_v2(
                Bucket=CONFIG.STORAGE_BUCKET, Prefix=f"knowledge/{admin.workspace_id}/"
            )
        assert not objects.get("Contents")
        enqueue.assert_not_awaited()

        token = UserService(db_session).create_verification_token(admin.user)
        confirmed = await test_client.post("/auth/verify-email", json={"token": token})
        assert confirmed.status_code == 200
        uploaded = await test_client.post("/knowledge", files=files, headers=headers)

    assert uploaded.status_code == 201
    data = uploaded.json()
    assert data["filename"] == data["original_filename"] == "test.pdf"
    assert data["content_type"] == "application/pdf"
    assert data["status"] == "processing"
    enqueue.assert_awaited_once_with(data["id"], str(admin.workspace_id))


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


async def test_sync_knowledge_queued(test_client, auth_headers, create_assistant):
    await create_assistant()
    with patch("src.api.knowledge.sync_knowledge_assistant_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post("/knowledge/sync", json={"reason": "manual"}, headers=auth_headers)

        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "queued"
        assert data["reason"] == "manual"
        assert mock_task.kiq.await_count >= 1


async def test_sync_knowledge_force_reason(test_client, auth_headers, create_assistant):
    await create_assistant()
    with patch("src.api.knowledge.sync_knowledge_assistant_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post("/knowledge/sync", json={"reason": "force"}, headers=auth_headers)

        assert response.status_code == 202
        data = response.json()
        assert data["reason"] == "force"
        assert mock_task.kiq.await_count >= 1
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


async def test_delete_document_member_forbidden(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    fake_id = str(uuid4())

    response = await test_client.delete(f"/knowledge/{fake_id}", headers=member_headers)

    assert response.status_code == 403


@pytest.mark.parametrize(
    ("method", "path", "service_type", "dependency", "operation"),
    [
        ("DELETE", "/knowledge", KnowledgeService, get_knowledge_service, "delete_document"),
        ("PATCH", "/assistants", AssistantService, get_assistant_service, "update_assistant"),
        ("DELETE", "/assistants", AssistantService, get_assistant_service, "delete_assistant"),
    ],
    ids=["knowledge-delete", "assistant-update", "assistant-delete"],
)
async def test_knowledge_mutations_share_retryable_cleanup_error(method, path, service_type, dependency, operation):
    target_id, workspace_id = uuid4(), uuid4()
    service = AsyncMock(spec=service_type)
    mutation = getattr(service, operation)
    mutation.side_effect = KnowledgeDeletionError("provider secret must not cross the API boundary")
    workspace = ActiveWorkspace(workspace_id, WorkspaceRoleEnum.ADMIN)
    app = FastAPI()
    app.include_router(knowledge_router)
    app.include_router(assistants_router)
    setup_exception_handlers(app)
    app.dependency_overrides[dependency] = lambda: service
    app.dependency_overrides[require_workspace_admin] = lambda: workspace
    app.dependency_overrides[require_workspace_member] = lambda: workspace
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as client:
        response = await client.request(
            method, f"{path}/{target_id}", json={"knowledge_document_ids": []} if method == "PATCH" else None
        )

    mutation.assert_awaited_once()
    assert mutation.await_args.args[0] == target_id
    assert mutation.await_args.args[-1] == workspace_id
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "code": "service_unavailable",
            "message": "Не удалось обновить базу знаний. Повторите попытку",
        }
    }


async def test_get_document_success(test_client, auth_headers, db_session, test_user):
    doc = KnowledgeDocument(
        filename="test.pdf",
        original_filename="test.pdf",
        content_type="application/pdf",
        file_size=1024,
        storage_key="knowledge/test/test.pdf",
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
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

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


async def test_download_document_missing_storage_object_is_404(test_client, auth_headers, db_session, test_user):
    doc = KnowledgeDocument(
        filename="ghost.pdf",
        original_filename="ghost.pdf",
        content_type="application/pdf",
        file_size=512,
        storage_key=f"knowledge/{test_user.workspace_id}/ghost-{uuid4().hex}.pdf",
        status=KnowledgeDocumentStatusEnum.READY,
        workspace_id=test_user.workspace_id,
    )
    db_session.add(doc)
    await db_session.commit()
    await db_session.refresh(doc)

    response = await test_client.get(f"/knowledge/{doc.id}/download", headers=auth_headers)

    assert response.status_code == 404
    assert "недоступен" in response.json()["error"]["message"].lower()
