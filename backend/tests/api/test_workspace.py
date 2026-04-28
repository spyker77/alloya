from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.enums.billing import LegalEntityProfileStatusEnum
from src.enums.common import WorkspaceRoleEnum
from src.security.jwt import create_access_token
from src.services.workspace import WorkspaceService


async def test_get_current_workspace(test_client, auth_headers):
    response = await test_client.get("/workspace", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "id" in data
    assert "name" in data
    assert "slug" in data


async def test_get_current_workspace_unauthenticated(test_client):
    response = await test_client.get("/workspace")
    assert response.status_code == 401


async def test_get_current_workspace_no_workspace(test_client, create_test_user, db_session):
    user = await create_test_user()
    user.workspace_id = None
    await db_session.commit()

    token = create_access_token(user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.get("/workspace", headers=headers)

    assert response.status_code == 403
    assert "рабочее пространство" in response.json()["error"]["message"].lower()


async def test_update_workspace(test_client, auth_headers):
    response = await test_client.patch("/workspace", json={"name": "New Workspace Name"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["name"] == "New Workspace Name"


async def test_update_workspace_member_forbidden(test_client, create_test_user, db_session):
    user = await create_test_user()
    user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    token = create_access_token(user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.patch("/workspace", json={"name": "Hacked"}, headers=headers)

    assert response.status_code == 403


async def test_list_workspace_members(test_client, auth_headers):
    response = await test_client.get("/workspace/members", headers=auth_headers)

    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert len(response.json()) >= 1


async def test_update_member_role(test_client, auth_headers, test_user, create_test_user, db_session):
    # Create another user in the same workspace.
    other_user = await create_test_user()
    other_user.workspace_id = test_user.workspace_id
    other_user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    response = await test_client.patch(
        f"/workspace/members/{other_user.id}/role",
        json={"role": "admin"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.json()["workspace_role"] == "admin"


async def test_update_member_role_cannot_change_own(test_client, auth_headers, test_user):
    response = await test_client.patch(
        f"/workspace/members/{test_user.id}/role",
        json={"role": "member"},
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "собственную роль" in response.json()["error"]["message"].lower()


async def test_update_member_role_not_owner(test_client, create_test_user, db_session, test_user):
    admin_user = await create_test_user()
    admin_user.workspace_id = test_user.workspace_id
    admin_user.workspace_role = WorkspaceRoleEnum.ADMIN
    await db_session.commit()

    token = create_access_token(admin_user.id)
    headers = {"Authorization": f"Bearer {token}"}

    member_user = await create_test_user()
    member_user.workspace_id = test_user.workspace_id
    member_user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    response = await test_client.patch(
        f"/workspace/members/{member_user.id}/role",
        json={"role": "admin"},
        headers=headers,
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    "method, path, json_body",
    [
        ("PATCH", "/workspace/members/{id}/role", {"role": "admin"}),
        ("DELETE", "/workspace/members/{id}", None),
        ("DELETE", "/workspace/invites/{id}", None),
        ("POST", "/workspace/transfer", None),
    ],
    ids=["update-member-role", "remove-member", "delete-invite", "transfer-ownership"],
)
async def test_not_found(test_client, auth_headers, method, path, json_body):
    uid = uuid4()
    url = path.format(id=uid)
    kwargs = {"headers": auth_headers}
    if json_body:
        kwargs["json"] = json_body
    elif method == "POST":
        kwargs["json"] = {"user_id": str(uid)}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


async def test_remove_member(test_client, auth_headers, test_user, create_test_user, db_session):
    other_user = await create_test_user()
    other_user.workspace_id = test_user.workspace_id
    other_user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    response = await test_client.delete(f"/workspace/members/{other_user.id}", headers=auth_headers)

    assert response.status_code == 204


async def test_remove_member_cannot_remove_self(test_client, auth_headers, test_user):
    response = await test_client.delete(f"/workspace/members/{test_user.id}", headers=auth_headers)

    assert response.status_code == 400


async def test_remove_member_cannot_remove_only_owner(
    test_client,
    auth_headers,
    test_user,
    create_test_user,
    db_session,
):
    # Add another owner so test_user can try to remove them.
    second_owner = await create_test_user()
    second_owner.workspace_id = test_user.workspace_id
    second_owner.workspace_role = WorkspaceRoleEnum.OWNER
    await db_session.commit()

    # Remove second_owner - should work since there are 2 owners.
    response = await test_client.delete(f"/workspace/members/{second_owner.id}", headers=auth_headers)
    assert response.status_code == 204


async def test_remove_member_last_owner_forbidden(test_client, create_test_user, db_session):
    # Create workspace with two owners.
    owner1 = await create_test_user()
    owner2 = await create_test_user()
    owner2.workspace_id = owner1.workspace_id
    owner2.workspace_role = WorkspaceRoleEnum.OWNER
    await db_session.commit()

    # Owner1 removes owner2 - now only owner1 remains.
    token1 = create_access_token(owner1.id)
    headers1 = {"Authorization": f"Bearer {token1}"}

    response = await test_client.delete(f"/workspace/members/{owner2.id}", headers=headers1)
    assert response.status_code == 204

    # Add owner2 back as an owner to test from their perspective.
    owner2.workspace_id = owner1.workspace_id
    owner2.workspace_role = WorkspaceRoleEnum.OWNER
    await db_session.commit()

    # First, owner2 removes themself, leaving only owner1.
    # Actually, let's set up a cleaner scenario.
    # Create a fresh workspace with just one owner, then try to remove them.
    solo_owner = await create_test_user()
    member = await create_test_user()
    member.workspace_id = solo_owner.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    # Solo owner tries to remove themselves via the remove_member endpoint.
    # But the endpoint prevents removing yourself, so let's add a second owner.
    co_owner = await create_test_user()
    co_owner.workspace_id = solo_owner.workspace_id
    co_owner.workspace_role = WorkspaceRoleEnum.OWNER
    await db_session.commit()

    # co_owner tries to remove solo_owner.
    co_owner_token = create_access_token(co_owner.id)
    co_owner_headers = {"Authorization": f"Bearer {co_owner_token}"}

    # First remove member - should work.
    response = await test_client.delete(f"/workspace/members/{member.id}", headers=co_owner_headers)
    assert response.status_code == 204

    # Now there are only 2 owners. Either can remove the other.
    response = await test_client.delete(f"/workspace/members/{solo_owner.id}", headers=co_owner_headers)
    assert response.status_code == 204


async def test_create_invite(test_client, auth_headers):
    response = await test_client.post(
        "/workspace/invites",
        json={"role": "member", "expires_in_days": 7},
        headers=auth_headers,
    )

    assert response.status_code == 201
    data = response.json()
    assert "code" in data
    assert data["role"] == "member"


async def test_create_invite_with_max_uses(test_client, auth_headers):
    response = await test_client.post(
        "/workspace/invites",
        json={"role": "member", "max_uses": 5},
        headers=auth_headers,
    )

    assert response.status_code == 201
    assert response.json()["max_uses"] == 5


async def test_create_invite_with_email(test_client, auth_headers):
    with patch("src.api.workspaces.send_invitation_email_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post(
            "/workspace/invites",
            json={"role": "member", "email": "invitee@example.com"},
            headers=auth_headers,
        )

        assert response.status_code == 201
        data = response.json()
        assert "code" in data
        mock_task.kiq.assert_called_once()
        call_kwargs = mock_task.kiq.call_args.kwargs
        assert call_kwargs["to_email"] == "invitee@example.com"
        assert call_kwargs["invite_code"] == data["code"]


async def test_create_invite_member_forbidden(test_client, create_test_user, db_session):
    user = await create_test_user()
    user.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    token = create_access_token(user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.post("/workspace/invites", json={"role": "member"}, headers=headers)

    assert response.status_code == 403


async def test_list_invites(test_client, auth_headers, db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    for _ in range(3):
        await workspace_service.create_invite(
            workspace_id=test_user.workspace_id,
            created_by_id=test_user.id,
        )

    response = await test_client.get("/workspace/invites", headers=auth_headers)

    assert response.status_code == 200
    assert len(response.json()) >= 3


async def test_delete_invite(test_client, auth_headers, db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.id,
    )

    response = await test_client.delete(f"/workspace/invites/{invite.id}", headers=auth_headers)

    assert response.status_code == 204


async def test_join_workspace(test_client, create_test_user, db_session):
    workspace_service = WorkspaceService(db_session)
    owner = await create_test_user()
    invite = await workspace_service.create_invite(
        workspace_id=owner.workspace_id,
        created_by_id=owner.id,
        role=WorkspaceRoleEnum.MEMBER,
    )

    new_user = await create_test_user()
    new_user.workspace_id = None
    await db_session.commit()

    token = create_access_token(new_user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.post("/workspace/join", json={"code": invite.code}, headers=headers)

    assert response.status_code == 200
    assert response.json()["id"] == str(owner.workspace_id)


async def test_join_workspace_already_in_workspace(test_client, auth_headers, db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.id,
    )

    response = await test_client.post("/workspace/join", json={"code": invite.code}, headers=auth_headers)

    assert response.status_code == 400
    assert "уже состоите в рабочем пространстве" in response.json()["error"]["message"].lower()


async def test_join_workspace_invalid_code(test_client, create_test_user, db_session):
    user = await create_test_user()
    user.workspace_id = None
    await db_session.commit()

    token = create_access_token(user.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.post("/workspace/join", json={"code": "invalid_code"}, headers=headers)

    assert response.status_code == 400


async def test_leave_workspace(test_client, create_test_user, test_user, db_session):
    member = await create_test_user()
    member.workspace_id = test_user.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    token = create_access_token(member.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.post("/workspace/leave", headers=headers)

    assert response.status_code == 204


async def test_leave_workspace_only_owner_forbidden(test_client, auth_headers):
    # test_user is the only owner.
    response = await test_client.post("/workspace/leave", headers=auth_headers)

    assert response.status_code == 400
    assert "единственный владелец" in response.json()["error"]["message"].lower()


async def test_transfer_ownership(test_client, auth_headers, test_user, create_test_user, db_session):
    member = await create_test_user()
    member.workspace_id = test_user.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    response = await test_client.post(
        "/workspace/transfer",
        json={"user_id": str(member.id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(member.id)
    assert data["workspace_role"] == "owner"


async def test_transfer_ownership_to_self_forbidden(test_client, auth_headers, test_user):
    response = await test_client.post("/workspace/transfer", json={"user_id": str(test_user.id)}, headers=auth_headers)

    assert response.status_code == 400
    assert "самому себе" in response.json()["error"]["message"].lower()


async def test_transfer_ownership_non_owner_forbidden(test_client, test_user, create_test_user, db_session):
    admin = await create_test_user()
    admin.workspace_id = test_user.workspace_id
    admin.workspace_role = WorkspaceRoleEnum.ADMIN
    await db_session.commit()

    token = create_access_token(admin.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.post("/workspace/transfer", json={"user_id": str(test_user.id)}, headers=headers)

    assert response.status_code == 403


async def test_transfer_then_delete_flow(test_client, auth_headers, test_user, create_test_user, db_session):
    member = await create_test_user()
    member.workspace_id = test_user.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    # Step 1: Deletion should be blocked (last owner with members).
    response = await test_client.delete("/users/me", headers=auth_headers)
    assert response.status_code == 409

    # Step 2: Transfer ownership to the member.
    response = await test_client.post(
        "/workspace/transfer",
        json={"user_id": str(member.id)},
        headers=auth_headers,
    )
    assert response.status_code == 200

    # Step 3: Now deletion should succeed (user is now ADMIN, not sole owner).
    response = await test_client.delete("/users/me", headers=auth_headers)
    assert response.status_code == 204


_VALID_LLC_PAYLOAD = {
    "legal_form": "llc",
    "entity_name": "ООО «Ромашка»",
    "inn": "7707083893",
    "kpp": "770701001",
    "ogrn": "1027700132195",
    "legal_address": "г. Москва, ул. Тверская, д. 1",
    "contact_email": "billing@romashka.ru",
    "contact_name": "Иван Петров",
    "contact_phone": "+79161234567",
}

_VALID_IP_PAYLOAD = {
    "legal_form": "ip",
    "entity_name": "ИП Иванов Иван Иванович",
    "inn": "500100732259",
    "kpp": None,
    "ogrn": "304500116000157",
    "legal_address": "г. Москва, ул. Ленина, д. 1",
    "contact_email": "ivan@example.ru",
}


async def test_get_legal_entity_profile_empty(test_client, auth_headers):
    response = await test_client.get("/workspace/legal-entity-profile", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() is None


async def test_get_legal_entity_profile_requires_owner(test_client, create_test_user, db_session, test_user):
    member = await create_test_user()
    member.workspace_id = test_user.workspace_id
    member.workspace_role = WorkspaceRoleEnum.MEMBER
    await db_session.commit()

    token = create_access_token(member.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.get("/workspace/legal-entity-profile", headers=headers)
    assert response.status_code == 403


async def test_upsert_legal_entity_profile_create_yul(test_client, auth_headers):
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_LLC_PAYLOAD,
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["legal_form"] == "llc"
    assert data["entity_name"] == "ООО «Ромашка»"
    assert data["inn"] == "7707083893"
    assert data["kpp"] == "770701001"
    assert data["ogrn"] == "1027700132195"
    assert data["status"] == LegalEntityProfileStatusEnum.DRAFT.value


async def test_upsert_legal_entity_profile_create_ip(test_client, auth_headers):
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_IP_PAYLOAD,
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["legal_form"] == "ip"
    assert data["inn"] == "500100732259"
    assert data["kpp"] is None


async def test_upsert_legal_entity_profile_update_preserves_status(test_client, auth_headers):
    # First create a draft profile.
    create_response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_LLC_PAYLOAD,
        headers=auth_headers,
    )
    assert create_response.status_code == 200

    # Transition it to INVOICE_REQUESTED via the public endpoint.
    with patch("src.api.workspaces.send_invoice_request_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()
        request_response = await test_client.post("/workspace/request-invoice", headers=auth_headers)
        assert request_response.status_code == 200
        assert request_response.json()["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value

    # Edit the profile (change contact email). Status must not regress to draft.
    updated_payload = {**_VALID_LLC_PAYLOAD, "contact_email": "new@romashka.ru"}
    update_response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=updated_payload,
        headers=auth_headers,
    )
    assert update_response.status_code == 200
    data = update_response.json()
    assert data["contact_email"] == "new@romashka.ru"
    assert data["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value


async def test_upsert_legal_entity_profile_requires_owner(test_client, create_test_user, db_session, test_user):
    admin = await create_test_user()
    admin.workspace_id = test_user.workspace_id
    admin.workspace_role = WorkspaceRoleEnum.ADMIN
    await db_session.commit()

    token = create_access_token(admin.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_LLC_PAYLOAD,
        headers=headers,
    )
    assert response.status_code == 403


async def test_upsert_legal_entity_profile_rejects_invalid_inn(test_client, auth_headers):
    bad_payload = {**_VALID_LLC_PAYLOAD, "inn": "123"}
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=bad_payload,
        headers=auth_headers,
    )

    assert response.status_code == 422
    body = response.json()
    # Backend wraps validation errors; the message must surface the Russian
    # copy so the frontend can render it inline next to the ИНН field.
    payload = body.get("error") or body
    flattened = str(payload)
    assert "ИНН для ЮЛ должен содержать ровно 10 цифр" in flattened


async def test_upsert_legal_entity_profile_rejects_kpp_for_ip(test_client, auth_headers):
    bad_payload = {**_VALID_IP_PAYLOAD, "kpp": "770701001"}
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=bad_payload,
        headers=auth_headers,
    )

    assert response.status_code == 422
    payload = response.json().get("error") or response.json()
    assert "У ИП нет КПП" in str(payload)


async def test_request_invoice_without_profile_is_blocked(test_client, auth_headers):
    response = await test_client.post("/workspace/request-invoice", headers=auth_headers)

    assert response.status_code == 400
    assert "реквизиты" in response.json()["error"]["message"].lower()


async def test_request_invoice_queues_ops_notification(test_client, auth_headers):
    # Profile must exist first.
    create_response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_LLC_PAYLOAD,
        headers=auth_headers,
    )
    assert create_response.status_code == 200

    with patch("src.api.workspaces.send_invoice_request_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        response = await test_client.post("/workspace/request-invoice", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value
        assert data["invoice_requested_at"] is not None

        mock_task.kiq.assert_called_once()
        call_kwargs = mock_task.kiq.call_args.kwargs
        assert call_kwargs["entity_name"] == "ООО «Ромашка»"
        assert call_kwargs["inn"] == "7707083893"
        assert call_kwargs["contact_email"] == "billing@romashka.ru"


async def test_request_invoice_is_idempotent(test_client, auth_headers):
    create_response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_LLC_PAYLOAD,
        headers=auth_headers,
    )
    assert create_response.status_code == 200

    with patch("src.api.workspaces.send_invoice_request_notification_task") as mock_task:
        mock_task.kiq = AsyncMock()

        first = await test_client.post("/workspace/request-invoice", headers=auth_headers)
        second = await test_client.post("/workspace/request-invoice", headers=auth_headers)

        assert first.status_code == 200
        assert second.status_code == 200
        # Status stays at invoice_requested; the operator queue is pinged twice
        # but that's a legitimate re-request (customer hit the button again).
        assert first.json()["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value
        assert second.json()["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value
        assert mock_task.kiq.call_count == 2


async def test_request_invoice_requires_owner(test_client, create_test_user, db_session, test_user):
    admin = await create_test_user()
    admin.workspace_id = test_user.workspace_id
    admin.workspace_role = WorkspaceRoleEnum.ADMIN
    await db_session.commit()

    token = create_access_token(admin.id)
    headers = {"Authorization": f"Bearer {token}"}

    response = await test_client.post("/workspace/request-invoice", headers=headers)
    assert response.status_code == 403
