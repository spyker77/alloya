from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy import select

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.knowledge import KnowledgeBackendEnum
from src.enums.telephony import CallStatusEnum
from src.models.call import Call
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.user import User
from src.models.workspace import Workspace
from src.services.knowledge_backends import FakeKnowledgeBackend, get_knowledge_backend
from src.services.user import UserService
from src.taskiq.tasks.maintenance import retry_pending_external_deletions_task
from src.utils.time_utils import utcnow


async def test_get_my_profile(test_client, test_user, auth_headers):
    response = await test_client.get("/users/me", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["email"] == test_user.user.email
    assert data["id"] == str(test_user.user.id)


async def test_export_my_data_requires_auth(test_client):
    response = await test_client.get("/users/me/export")

    assert response.status_code == 401


async def test_export_my_data(test_client, test_user, auth_headers):
    response = await test_client.get("/users/me/export", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["profile"]["email"] == test_user.user.email
    assert data["profile"]["id"] == str(test_user.user.id)
    assert "password_hash" not in data["profile"]
    assert "token_version" not in data["profile"]
    assert len(data["memberships"]) >= 1
    assert isinstance(data["notification_channels"], list)
    assert data["processing_info"]["operator"]
    assert data["processing_info"]["policy_url"] == "/privacy"
    assert "exported_at" in data


async def test_update_my_profile(test_client, auth_headers):
    update_data = {"email": f"updated-{uuid4()}@example.com"}

    response = await test_client.patch("/users/me", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == update_data["email"]


async def test_update_my_profile_ignores_is_active(test_client, auth_headers, test_user, db_session):
    response = await test_client.patch("/users/me", json={"name": "Changed", "is_active": False}, headers=auth_headers)
    assert response.status_code == 200
    await db_session.refresh(test_user.user)
    assert test_user.user.is_active is True


async def test_update_my_profile_duplicate_email(test_client, create_test_user, auth_headers):
    other_user = await create_test_user(email="existing@example.com")

    response = await test_client.patch("/users/me", json={"email": other_user.user.email}, headers=auth_headers)

    assert response.status_code == 409
    assert "уже используется" in response.json()["error"]["message"].lower()


async def test_update_my_profile_same_email(test_client, test_user, auth_headers):
    response = await test_client.patch("/users/me", json={"email": test_user.user.email}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email"] == test_user.user.email


async def test_update_my_profile_user_deleted(test_client, auth_headers, test_user, db_session):
    user_service = UserService(db_session)
    await user_service.delete_user(test_user.user.id)

    response = await test_client.patch("/users/me", json={"email": "new@example.com"}, headers=auth_headers)

    assert response.status_code == 401


async def test_change_password(test_client, test_user, auth_headers):
    change_data = {"current_password": test_user.password, "new_password": "newpassword456"}

    response = await test_client.post("/auth/password/change", json=change_data, headers=auth_headers)

    assert response.status_code == 204


async def test_change_password_wrong_current(test_client, auth_headers):
    change_data = {"current_password": "wrongpassword", "new_password": "newpassword456"}

    response = await test_client.post("/auth/password/change", json=change_data, headers=auth_headers)

    assert response.status_code == 400
    assert "неверный" in response.json()["error"]["message"].lower()


async def test_delete_my_account_solo_owner(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.services.compliance.delete_file", AsyncMock())
    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204


async def _indexed_knowledge(create_assistant, create_knowledge_document):
    backend = get_knowledge_backend()
    file_id = await backend.upload_file("facts.txt", b"private fact", "text/plain")
    store_id = await backend.create_store("account knowledge")
    await backend.attach(store_id, file_id)
    assistant = await create_assistant()
    assistant.vector_store_id = store_id
    document = await create_knowledge_document(vector_store_file_id=file_id)
    return file_id, store_id, document.storage_key


async def test_delete_my_account_purges_external_stores(
    test_client,
    auth_headers,
    create_call,
    create_assistant,
    create_knowledge_document,
    db_session,
    test_user,
    monkeypatch,
):
    monkeypatch.setattr(CONFIG, "KNOWLEDGE_BACKEND", KnowledgeBackendEnum.FAKE)
    file_id, store_id, document_key = await _indexed_knowledge(create_assistant, create_knowledge_document)
    call = await create_call(with_recording=True)
    user_id, workspace_id, recording_key = test_user.user.id, test_user.workspace_id, call.recording_key
    assert FakeKnowledgeBackend._file_path(file_id).exists()
    assert FakeKnowledgeBackend._store_path(store_id).exists()
    delete_storage = AsyncMock()
    monkeypatch.setattr("src.services.compliance.delete_file", delete_storage)

    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204
    db_session.expire_all()
    assert await db_session.get(User, user_id) is None
    assert await db_session.get(Workspace, workspace_id) is None
    assert not FakeKnowledgeBackend._file_path(file_id).exists()
    assert not FakeKnowledgeBackend._store_path(store_id).exists()
    assert list(await db_session.scalars(select(PendingExternalDeletion))) == []
    delete_storage.assert_any_await(recording_key)
    delete_storage.assert_any_await(document_key)


async def test_delete_my_account_defers_what_storage_refuses_and_still_completes(
    test_client,
    auth_headers,
    create_call,
    create_assistant,
    create_knowledge_document,
    db_session,
    test_user,
    monkeypatch,
):
    monkeypatch.setattr(CONFIG, "KNOWLEDGE_BACKEND", KnowledgeBackendEnum.FAKE)
    file_id, store_id, document_key = await _indexed_knowledge(create_assistant, create_knowledge_document)
    call = await create_call(with_recording=True)
    call_id, recording_key = call.id, call.recording_key
    user_id, workspace_id = test_user.user.id, test_user.workspace_id
    with monkeypatch.context() as failing:
        for owner, name in ((FakeKnowledgeBackend, "delete_file"), (FakeKnowledgeBackend, "delete_store")):
            failing.setattr(owner, name, AsyncMock(side_effect=RuntimeError("provider secret")))
        failing.setattr("src.services.compliance.delete_file", AsyncMock(side_effect=RuntimeError("provider secret")))

        response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 204
    db_session.expire_all()
    assert await db_session.get(User, user_id) is None
    assert await db_session.get(Call, call_id) is None
    queued = list(await db_session.scalars(select(PendingExternalDeletion)))
    assert {(row.kind, row.reference) for row in queued} == {
        (ExternalObjectKindEnum.STORAGE_OBJECT, recording_key),
        (ExternalObjectKindEnum.STORAGE_OBJECT, document_key),
        (ExternalObjectKindEnum.VECTOR_STORE, store_id),
        (ExternalObjectKindEnum.YANDEX_FILE, file_id),
    }
    assert FakeKnowledgeBackend._file_path(file_id).exists()
    assert FakeKnowledgeBackend._store_path(store_id).exists()
    for row in queued:
        assert row.workspace_id == workspace_id
        assert "provider secret" in (row.last_error or "")
        row.next_attempt_at = utcnow() - timedelta(minutes=1)
    await db_session.commit()
    delete_storage = AsyncMock()
    monkeypatch.setattr("src.services.compliance.delete_file", delete_storage)

    result = await retry_pending_external_deletions_task()

    assert result == {"due": 4, "finished": 4, "failed": 0, "alerted": 0}
    assert list(await db_session.scalars(select(PendingExternalDeletion))) == []
    assert not FakeKnowledgeBackend._file_path(file_id).exists()
    assert not FakeKnowledgeBackend._store_path(store_id).exists()
    delete_storage.assert_any_await(recording_key)
    delete_storage.assert_any_await(document_key)


async def test_delete_my_account_refuses_active_calls(test_client, auth_headers, create_call, db_session, test_user):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    call_id = call.id
    user_id = test_user.user.id

    response = await test_client.delete("/users/me", headers=auth_headers)

    assert response.status_code == 409
    assert await db_session.get(Workspace, test_user.workspace_id) is not None
    assert await db_session.get(User, user_id) is not None
    assert await db_session.get(Call, call_id) is not None


async def test_delete_my_account_co_owner(test_client, test_user, member_in_workspace, auth_headers_for):
    await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.OWNER)

    headers = auth_headers_for(test_user)

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 204


async def test_delete_my_account_last_owner_with_members_blocked(
    test_client,
    test_user,
    member_in_workspace,
    auth_headers_for,
):
    await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    headers = auth_headers_for(test_user)

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["message"] == (
        "Нельзя удалить аккаунт, пока вы единственный владелец рабочего пространства с другими участниками. "
        "Сначала назначьте другого владельца"
    )


async def test_delete_my_account_non_owner(test_client, test_user, member_in_workspace, auth_headers_for):
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    headers = auth_headers_for(member)

    response = await test_client.delete("/users/me", headers=headers)

    assert response.status_code == 204


async def test_get_my_consents_requires_auth(test_client):
    response = await test_client.get("/users/me/consents")

    assert response.status_code == 401


async def test_get_my_consents_defaults_to_not_granted(test_client, auth_headers):
    response = await test_client.get("/users/me/consents", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {"marketing_email": False}


async def test_update_my_consents_grant_then_withdraw(test_client, auth_headers):
    grant = await test_client.patch("/users/me/consents", json={"marketing_email": True}, headers=auth_headers)
    assert grant.status_code == 200
    assert grant.json()["marketing_email"] is True
    assert (await test_client.get("/users/me/consents", headers=auth_headers)).json()["marketing_email"] is True
    withdraw = await test_client.patch("/users/me/consents", json={"marketing_email": False}, headers=auth_headers)
    assert withdraw.status_code == 200
    assert withdraw.json()["marketing_email"] is False
    assert (await test_client.get("/users/me/consents", headers=auth_headers)).json()["marketing_email"] is False
