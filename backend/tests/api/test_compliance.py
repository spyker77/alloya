from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.compliance import ComplianceAuditActionEnum, ExternalObjectKindEnum
from src.enums.knowledge import KnowledgeBackendEnum
from src.enums.telephony import CALL_TERMINAL_STATUSES, CallDirectionEnum, CallSessionStatusEnum, CallStatusEnum
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.compliance_audit_event import ComplianceAuditEvent
from src.models.pending_external_deletion import PendingExternalDeletion
from src.services import compliance as compliance_module
from src.services.call_session import HANDLER_ID, CallSessionService
from src.services.compliance import (
    WorkspaceStorageKeys,
    collect_workspace_storage_keys,
    defer_external_deletion,
    purge_workspace_external_data,
)
from src.utils.time_utils import utcnow


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/compliance/erase", {"json": {"phone_number": "+1234567890"}}),
        ("get", "/compliance/export", {"params": {"phone_number": "+1234567890"}}),
    ],
)
async def test_unauthenticated(test_client, method, path, kwargs):
    response = await getattr(test_client, method)(path, **kwargs)

    assert response.status_code == 401


@pytest.mark.parametrize(
    "role,method,path,kwargs",
    [
        (WorkspaceRoleEnum.MEMBER, "post", "/compliance/erase", {"json": {"phone_number": "+1234567890"}}),
        (WorkspaceRoleEnum.MEMBER, "get", "/compliance/export", {"params": {"phone_number": "+1234567890"}}),
        (WorkspaceRoleEnum.VIEWER, "post", "/compliance/erase", {"json": {"phone_number": "+1234567890"}}),
    ],
)
async def test_forbidden_roles(test_client, create_auth_headers, role, method, path, kwargs):
    headers = await create_auth_headers(workspace_role=role)

    response = await getattr(test_client, method)(path, headers=headers, **kwargs)

    assert response.status_code == 403


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/compliance/erase", {"json": {"phone_number": "+9999999999"}}),
        ("get", "/compliance/export", {"params": {"phone_number": "+9999999999"}}),
    ],
)
async def test_admin_allowed(test_client, create_auth_headers, method, path, kwargs):
    admin_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.ADMIN)

    response = await getattr(test_client, method)(path, headers=admin_headers, **kwargs)

    assert response.status_code == 200


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("post", "/compliance/erase", {"json": {}}),
        ("post", "/compliance/erase", {"json": {"phone_number": "ab"}}),
        ("post", "/compliance/erase", {"json": {"phone_number": "+" + "1" * 20}}),
        ("get", "/compliance/export", {"params": {}}),
        ("get", "/compliance/export", {"params": {"phone_number": "ab"}}),
    ],
)
async def test_validation_errors(test_client, auth_headers, method, path, kwargs):
    response = await getattr(test_client, method)(path, headers=auth_headers, **kwargs)

    assert response.status_code == 422


async def test_export_no_matching_calls(test_client, auth_headers):
    response = await test_client.get("/compliance/export", params={"phone_number": "+9999999999"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["phone_number"] == "+9999999999"
    assert data["total_calls"] == 0
    assert data["calls"] == []


async def test_export_rejects_workspace_api_keys(test_client, admin_api_key_headers):
    response = await test_client.get(
        "/compliance/export",
        params={"phone_number": "+79990000001"},
        headers=admin_api_key_headers,
    )
    assert response.status_code == 403


async def test_export_writes_person_scoped_access_evidence(test_client, auth_headers, db_session, test_user):
    response = await test_client.get(
        "/compliance/export",
        params={"phone_number": "+79990000001"},
        headers=auth_headers,
    )
    assert response.status_code == 200

    event = (
        await db_session.execute(
            select(ComplianceAuditEvent).where(ComplianceAuditEvent.action == ComplianceAuditActionEnum.EXPORT)
        )
    ).scalar_one()
    assert event.workspace_id == test_user.workspace_id
    assert event.requested_by_id == test_user.user.id
    assert event.subject_last4 == "0001"
    assert event.subject_digest != "+79990000001"


@pytest.mark.parametrize(
    "direction,called,outgoing,expected_direction",
    [
        (CallDirectionEnum.OUTGOING, "+7917012345", "+79301234567", "outgoing"),
        (CallDirectionEnum.INCOMING, "+79301234567", "+7917012345", "incoming"),
    ],
)
async def test_export_matches_phone_by_direction(
    test_client,
    auth_headers,
    create_call,
    db_session,
    direction,
    called,
    outgoing,
    expected_direction,
):
    await create_call(direction=direction, called_number=called, outgoing_number=outgoing)
    await db_session.commit()

    response = await test_client.get("/compliance/export", params={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total_calls"] == 1
    assert data["calls"][0]["direction"] == expected_direction


async def test_export_excludes_non_matching_calls(test_client, auth_headers, create_call, db_session):
    await create_call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await create_call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+1555999999",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    response = await test_client.get("/compliance/export", params={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["total_calls"] == 1


async def test_export_cross_workspace_isolation(
    test_client,
    create_call,
    create_test_user,
    db_session,
    auth_headers_for,
):
    other_user = await create_test_user()

    await create_call(
        owner=other_user,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    response = await test_client.get(
        "/compliance/export",
        params={"phone_number": "+7917012345"},
        headers=auth_headers_for(other_user),
    )
    assert response.status_code == 200
    assert response.json()["total_calls"] == 1

    third_user = await create_test_user()
    response2 = await test_client.get(
        "/compliance/export",
        params={"phone_number": "+7917012345"},
        headers=auth_headers_for(third_user),
    )
    assert response2.status_code == 200
    assert response2.json()["total_calls"] == 0


async def test_erase_no_matching_calls(test_client, auth_headers):
    response = await test_client.post("/compliance/erase", json={"phone_number": "+9999999999"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["phone_number"] == "+9999999999"
    assert data["calls_deleted"] == 0
    assert data["recordings_deleted"] == 0
    assert data["campaigns_scrubbed"] == 0


async def test_erase_deletes_calls_and_recordings(test_client, auth_headers, create_call, db_session, monkeypatch):
    call = await create_call(
        with_recording=True,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    captured_id, recording_key = call.id, call.recording_key
    second = await create_call(called_number="+7917012345")
    second_id = second.id
    parent = await create_call(status=CallStatusEnum.PROCESSING, called_number="+79301234567")
    moving = await create_call(status=CallStatusEnum.SCHEDULED, called_number="+79301234567", parent_call_id=parent.id)
    moving_id = moving.id
    await db_session.commit()
    monkeypatch.setattr(compliance_module, "CALL_ERASURE_BATCH_SIZE", 1)
    erase_guidelines = compliance_module.erase_call_guidelines
    batches = []

    async def move_unmatched_child_then_erase(db, captured):
        batches.append(list((await db.execute(captured)).all()))
        await db.execute(update(Call).where(Call.id == moving_id).values(called_number="+7917012345"))
        return await erase_guidelines(db, captured)

    monkeypatch.setattr(compliance_module, "erase_call_guidelines", move_unmatched_child_then_erase)

    with patch("src.services.compliance.delete_file", new_callable=AsyncMock) as mock_delete_file:
        response = await test_client.post(
            "/compliance/erase",
            json={"phone_number": "+7917012345"},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["calls_deleted"] == 2
        assert data["recordings_deleted"] == 1
        mock_delete_file.assert_awaited_once_with(recording_key)
        assert len(batches) == 2 and all(len(batch) == 1 for batch in batches)
        assert {row.id for batch in batches for row in batch} == {captured_id, second_id}
        assert await db_session.scalar(select(Call.id).where(Call.id.in_((captured_id, second_id)))) is None
        assert await db_session.scalar(select(Call.called_number).where(Call.id == moving_id)) == "+7917012345"


@pytest.mark.parametrize(
    "has_matching_calls,expected_calls_deleted",
    [
        (True, 0),
        (False, 0),
    ],
    ids=["with_unrelated_calls", "without_any_calls"],
)
async def test_erase_scrubs_campaigns(
    monkeypatch,
    test_client,
    auth_headers,
    create_call,
    create_campaign,
    db_session,
    has_matching_calls,
    expected_calls_deleted,
):
    monkeypatch.setattr("src.services.compliance.delete_file", AsyncMock())
    if has_matching_calls:
        await create_call(
            direction=CallDirectionEnum.OUTGOING,
            called_number="+1555999999",
            outgoing_number="+79301234567",
        )
    await create_campaign(
        call_list=[
            {"phone": "+7917012345", "name": "Target Contact"},
            {"phone": "+7917099999", "name": "Other Contact"},
        ],
    )
    await db_session.commit()

    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["calls_deleted"] == expected_calls_deleted
    assert data["campaigns_scrubbed"] == 1


async def test_erase_defers_a_recording_the_store_refuses_and_still_erases_the_call(
    monkeypatch,
    test_client,
    auth_headers,
    create_call,
    db_session,
):
    monkeypatch.setattr(
        "src.services.compliance.delete_file",
        AsyncMock(side_effect=Exception("Storage unavailable")),
    )

    call = await create_call(
        with_recording=True,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()
    call_id = call.id

    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["recordings_deferred"] == 1
    assert (await db_session.execute(select(Call).where(Call.id == call_id))).scalar_one_or_none() is None
    queued = (
        await db_session.execute(
            select(PendingExternalDeletion).where(PendingExternalDeletion.reference == call.recording_key)
        )
    ).scalar_one()
    assert queued.kind == ExternalObjectKindEnum.STORAGE_OBJECT


@pytest.mark.parametrize(
    "status",
    [status for status in CallStatusEnum if status is CallStatusEnum.PROCESSING or status in CALL_TERMINAL_STATUSES],
)
async def test_erase_refuses_active_call(
    test_client,
    auth_headers,
    create_call,
    create_call_session,
    db_session,
    status,
):
    call = await create_call(
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
        status=status,
    )
    call_id = call.id
    session_id = None
    if status in CALL_TERMINAL_STATUSES:
        session = await create_call_session(call.id, None, call.workspace_id, handler_id=HANDLER_ID)
        session_id = session.id
        await db_session.commit()

    response = await test_client.post("/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers)

    assert response.status_code == 409
    assert await db_session.scalar(select(Call.id).where(Call.id == call_id)) == call_id
    if status in CALL_TERMINAL_STATUSES:
        assert (
            await db_session.scalar(select(CallSession.status).where(CallSession.id == session_id))
            is CallSessionStatusEnum.ACTIVE
        )
        ended = await CallSessionService(db_session).end_session(call_id)
        assert ended.status is CallSessionStatusEnum.ENDED
        response = await test_client.post(
            "/compliance/erase",
            json={"phone_number": "+7917012345"},
            headers=auth_headers,
        )
        assert response.status_code == 200
        assert response.json()["calls_deleted"] == 1
        assert await db_session.scalar(select(Call.id).where(Call.id == call_id)) is None
        assert await db_session.scalar(select(CallSession.id).where(CallSession.id == session_id)) is None


async def test_erase_cross_workspace_isolation(
    test_client,
    auth_headers,
    create_call,
    create_test_user,
    db_session,
):
    other_user = await create_test_user()

    await create_call(
        owner=other_user,
        direction=CallDirectionEnum.OUTGOING,
        called_number="+7917012345",
        outgoing_number="+79301234567",
    )
    await db_session.commit()

    with patch("src.services.compliance.delete_file", new_callable=AsyncMock) as mock_delete_file:
        response = await test_client.post(
            "/compliance/erase", json={"phone_number": "+7917012345"}, headers=auth_headers
        )

        assert response.status_code == 200
        assert response.json()["calls_deleted"] == 0
        mock_delete_file.assert_not_awaited()


async def test_collect_workspace_storage_keys(create_call, db_session, test_user):
    call = await create_call(with_recording=True)
    await db_session.commit()

    keys = await collect_workspace_storage_keys(db_session, test_user.workspace_id)

    assert call.recording_key in keys.recording_keys
    assert keys.document_keys == []
    assert keys.avatar_keys == []


async def test_collect_workspace_storage_keys_empty(db_session):
    keys = await collect_workspace_storage_keys(db_session, uuid4())

    assert keys.recording_keys == []
    assert keys.document_keys == []
    assert keys.avatar_keys == []


async def test_purge_workspace_external_data_counts(db_session, monkeypatch):
    monkeypatch.setattr(CONFIG, "KNOWLEDGE_BACKEND", KnowledgeBackendEnum.VECTOR_STORE)
    with (
        patch("src.services.compliance.delete_file", new_callable=AsyncMock) as mock_delete_file,
        patch("src.services.knowledge_backends.get_yandex_vector_store_client") as mock_yandex,
    ):
        mock_yandex.return_value.vector_stores.delete = AsyncMock(return_value=None)
        mock_yandex.return_value.files.delete = AsyncMock(return_value=None)

        counts = await purge_workspace_external_data(
            db_session,
            uuid4(),
            WorkspaceStorageKeys(
                recording_keys=["a.mp3", "b.mp3"],
                document_keys=["knowledge/x/doc.pdf"],
                avatar_keys=["avatars/y/a.webp"],
            ),
            vector_store_ids=["vs-a1", "vs-a2"],
            yandex_file_ids=["file-1"],
        )

        assert counts.recordings_deleted == 2
        assert counts.documents_deleted == 1
        assert counts.avatars_deleted == 1
        assert counts.vectors_dropped is True
        assert mock_delete_file.await_count == 4
        assert mock_yandex.return_value.vector_stores.delete.await_count == 2


async def test_purge_defers_what_the_providers_refuse_and_still_finishes(monkeypatch, db_session):
    monkeypatch.setattr(CONFIG, "KNOWLEDGE_BACKEND", KnowledgeBackendEnum.VECTOR_STORE)
    monkeypatch.setattr(
        "src.services.compliance.delete_file",
        AsyncMock(side_effect=Exception("storage unavailable")),
    )
    workspace_id = uuid4()
    with patch("src.services.knowledge_backends.get_yandex_vector_store_client") as mock_yandex:
        mock_yandex.return_value.vector_stores.delete = AsyncMock(side_effect=Exception("forbidden"))
        mock_yandex.return_value.files.delete = AsyncMock(return_value=None)

        counts = await purge_workspace_external_data(
            db_session,
            workspace_id,
            WorkspaceStorageKeys(["a.mp3"], [], []),
            vector_store_ids=["vs-xyz"],
            yandex_file_ids=["file-1"],
        )
    await db_session.commit()

    queued = (
        (
            await db_session.execute(
                select(PendingExternalDeletion).where(PendingExternalDeletion.workspace_id == workspace_id)
            )
        )
        .scalars()
        .all()
    )
    assert counts.deferred == 2
    assert counts.vectors_dropped is False
    assert sorted((row.kind, row.reference) for row in queued) == [
        (ExternalObjectKindEnum.STORAGE_OBJECT, "a.mp3"),
        (ExternalObjectKindEnum.VECTOR_STORE, "vs-xyz"),
    ]
    assert all(row.attempts == 1 and row.next_attempt_at > utcnow() for row in queued)


async def test_a_deferred_object_is_queued_once_even_when_two_erasures_hit_it(db_session):
    workspace_id = uuid4()
    error = RuntimeError("still down")

    await defer_external_deletion(db_session, ExternalObjectKindEnum.STORAGE_OBJECT, "same.mp3", workspace_id, error)
    await defer_external_deletion(db_session, ExternalObjectKindEnum.STORAGE_OBJECT, "same.mp3", workspace_id, error)
    await db_session.commit()

    rows = (
        (
            await db_session.execute(
                select(PendingExternalDeletion).where(PendingExternalDeletion.reference == "same.mp3")
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1


async def test_purge_workspace_external_data_skips_vector_store_when_unset(db_session):
    counts = await purge_workspace_external_data(
        db_session,
        uuid4(),
        WorkspaceStorageKeys([], [], []),
        vector_store_ids=None,
    )
    assert counts.vectors_dropped is False
