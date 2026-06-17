from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from src.enums.billing import LegalEntityProfileStatusEnum
from src.enums.common import WorkspaceRoleEnum
from src.models.workspace_membership import WorkspaceMembership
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


async def test_get_current_workspace_no_workspace(test_client, create_test_user, db_session, auth_headers_for):
    user = await create_test_user()
    # Capture the headers BEFORE expire_all so token construction doesn't trigger a lazy load.
    headers = auth_headers_for(user)

    await db_session.execute(delete(WorkspaceMembership).where(WorkspaceMembership.user_id == user.user.id))
    await db_session.commit()
    db_session.expire_all()

    response = await test_client.get("/workspace", headers=headers)

    assert response.status_code == 403
    assert "рабочему пространству" in response.json()["error"]["message"].lower()


async def test_update_workspace(test_client, auth_headers):
    response = await test_client.patch("/workspace", json={"name": "New Workspace Name"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["name"] == "New Workspace Name"


async def test_list_workspace_members(test_client, auth_headers):
    response = await test_client.get("/workspace/members", headers=auth_headers)

    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert len(response.json()) >= 1


async def test_update_member_role(
    test_client,
    auth_headers,
    test_user,
    member_in_workspace,
):
    other_user = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    response = await test_client.patch(
        f"/workspace/members/{other_user.user.id}/role",
        json={"role": "admin"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.json()["workspace_role"] == "admin"


async def test_update_member_role_cannot_change_own(test_client, auth_headers, test_user):
    response = await test_client.patch(
        f"/workspace/members/{test_user.user.id}/role",
        json={"role": "member"},
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "собственную роль" in response.json()["error"]["message"].lower()


async def test_update_member_role_not_owner(
    test_client,
    test_user,
    member_in_workspace,
    auth_headers_for,
):
    admin_user = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)

    headers = auth_headers_for(admin_user)

    member_user = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    response = await test_client.patch(
        f"/workspace/members/{member_user.user.id}/role",
        json={"role": "admin"},
        headers=headers,
    )

    assert response.status_code == 403


def test_workspace_role_can_assign():
    O, A, M, V = WorkspaceRoleEnum.OWNER, WorkspaceRoleEnum.ADMIN, WorkspaceRoleEnum.MEMBER, WorkspaceRoleEnum.VIEWER
    assert not O.can_assign(O)  # ownership only via transfer, never granted directly
    assert O.can_assign(A) and O.can_assign(M) and O.can_assign(V)
    assert not A.can_assign(O)  # the escalation block: admin can't mint owner
    assert A.can_assign(A) and A.can_assign(M) and A.can_assign(V)
    assert not M.can_assign(A)  # can't grant a role above your own


async def test_update_member_role_rejects_owner_grant(test_client, auth_headers, test_user, member_in_workspace):
    other = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)
    response = await test_client.patch(
        f"/workspace/members/{other.user.id}/role",
        json={"role": "owner"},
        headers=auth_headers,
    )
    assert response.status_code == 403


async def test_create_invite_rejects_owner_role(test_client, auth_headers):
    response = await test_client.post("/workspace/invites", json={"role": "owner"}, headers=auth_headers)
    assert response.status_code == 403


async def test_admin_cannot_invite_owner(test_client, test_user, member_in_workspace, auth_headers_for):
    admin = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)
    response = await test_client.post("/workspace/invites", json={"role": "owner"}, headers=auth_headers_for(admin))
    assert response.status_code == 403


async def test_admin_can_still_invite_member(test_client, test_user, member_in_workspace, auth_headers_for):
    admin = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)
    response = await test_client.post("/workspace/invites", json={"role": "member"}, headers=auth_headers_for(admin))
    assert response.status_code == 201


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


async def test_remove_member(test_client, auth_headers, test_user, member_in_workspace):
    other_user = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    response = await test_client.delete(f"/workspace/members/{other_user.user.id}", headers=auth_headers)

    assert response.status_code == 204


async def test_remove_member_cannot_remove_self(test_client, auth_headers, test_user):
    response = await test_client.delete(f"/workspace/members/{test_user.user.id}", headers=auth_headers)

    assert response.status_code == 400


async def test_remove_member_cannot_remove_only_owner(
    test_client,
    auth_headers,
    test_user,
    member_in_workspace,
):
    # Add another owner so test_user can try to remove them.
    second_owner = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.OWNER)

    # Remove second_owner - should work since there are 2 owners.
    response = await test_client.delete(f"/workspace/members/{second_owner.user.id}", headers=auth_headers)
    assert response.status_code == 204


async def test_remove_member_last_owner_forbidden(
    test_client, create_test_user, db_session, member_in_workspace, auth_headers_for
):
    solo_owner = await create_test_user()
    await member_in_workspace(solo_owner.workspace_id, WorkspaceRoleEnum.MEMBER)

    headers = auth_headers_for(solo_owner)

    # The last owner cannot be removed — request is rejected.
    response = await test_client.delete(f"/workspace/members/{solo_owner.user.id}", headers=headers)
    assert response.status_code in (400, 409)

    # The owner is still attached to the workspace.
    membership = (
        await db_session.execute(
            select(WorkspaceMembership).where(
                WorkspaceMembership.user_id == solo_owner.user.id,
                WorkspaceMembership.workspace_id == solo_owner.workspace_id,
            )
        )
    ).scalar_one_or_none()
    assert membership is not None
    assert membership.role == WorkspaceRoleEnum.OWNER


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


async def test_list_invites(test_client, auth_headers, db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    for _ in range(3):
        await workspace_service.create_invite(
            workspace_id=test_user.workspace_id,
            created_by_id=test_user.user.id,
        )

    response = await test_client.get("/workspace/invites", headers=auth_headers)

    assert response.status_code == 200
    assert len(response.json()) >= 3


async def test_delete_invite(test_client, auth_headers, db_session, test_user):
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.user.id,
    )

    response = await test_client.delete(f"/workspace/invites/{invite.id}", headers=auth_headers)

    assert response.status_code == 204


async def test_join_workspace_already_in_target_workspace(test_client, auth_headers, db_session, test_user):
    # Joining a workspace the user is already a member of must be rejected
    # (multi-membership is allowed, but only once per workspace).
    workspace_service = WorkspaceService(db_session)
    invite = await workspace_service.create_invite(
        workspace_id=test_user.workspace_id,
        created_by_id=test_user.user.id,
    )

    response = await test_client.post("/workspace/join", json={"code": invite.code}, headers=auth_headers)

    assert response.status_code == 400
    assert "уже состоите в этом рабочем пространстве" in response.json()["error"]["message"].lower()


async def test_leave_workspace(test_client, test_user, member_in_workspace, auth_headers_for):
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    headers = auth_headers_for(member)

    response = await test_client.post("/workspace/leave", headers=headers)

    assert response.status_code == 204


async def test_leave_workspace_only_owner_forbidden(test_client, auth_headers):
    # test_user is the only owner.
    response = await test_client.post("/workspace/leave", headers=auth_headers)

    assert response.status_code == 400
    assert "единственный владелец" in response.json()["error"]["message"].lower()


async def test_transfer_ownership(
    test_client,
    auth_headers,
    test_user,
    member_in_workspace,
):
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    response = await test_client.post(
        "/workspace/transfer",
        json={"user_id": str(member.user.id)},
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(member.user.id)
    assert data["workspace_role"] == "owner"


async def test_transfer_ownership_to_self_forbidden(test_client, auth_headers, test_user):
    response = await test_client.post(
        "/workspace/transfer", json={"user_id": str(test_user.user.id)}, headers=auth_headers
    )

    assert response.status_code == 400
    assert "самому себе" in response.json()["error"]["message"].lower()


async def test_transfer_ownership_non_owner_forbidden(
    test_client,
    test_user,
    member_in_workspace,
    auth_headers_for,
):
    admin = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.ADMIN)

    headers = auth_headers_for(admin)

    response = await test_client.post("/workspace/transfer", json={"user_id": str(test_user.user.id)}, headers=headers)

    assert response.status_code == 403


async def test_transfer_then_delete_flow(
    test_client,
    auth_headers,
    test_user,
    member_in_workspace,
):
    member = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.MEMBER)

    # Step 1: Deletion should be blocked (last owner with members).
    response = await test_client.delete("/users/me", headers=auth_headers)
    assert response.status_code == 409

    # Step 2: Transfer ownership to the member.
    response = await test_client.post(
        "/workspace/transfer",
        json={"user_id": str(member.user.id)},
        headers=auth_headers,
    )
    assert response.status_code == 200

    # Step 3: Now deletion should succeed (user is now ADMIN, not sole owner).
    response = await test_client.delete("/users/me", headers=auth_headers)
    assert response.status_code == 204


_VALID_LLC_PAYLOAD = {
    "legal_form": "ru_llc",
    "entity_name": "ООО «Ромашка»",
    "tax_id": "7707083893",
    "kpp": "770701001",
    "ogrn": "1027700132195",
    "legal_address": "г. Москва, ул. Тверская, д. 1",
    "contact_email": "billing@romashka.ru",
    "contact_name": "Иван Петров",
    "contact_phone": "+79161234567",
}

_VALID_IP_PAYLOAD = {
    "legal_form": "ru_ip",
    "entity_name": "ИП Иванов Иван Иванович",
    "tax_id": "500100732259",
    "kpp": None,
    "ogrn": "304500116000157",
    "legal_address": "г. Москва, ул. Ленина, д. 1",
    "contact_email": "ivan@example.ru",
}


async def test_get_legal_entity_profile_empty(test_client, auth_headers):
    response = await test_client.get("/workspace/legal-entity-profile", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() is None


async def test_upsert_legal_entity_profile_create_yul(test_client, auth_headers):
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=_VALID_LLC_PAYLOAD,
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["legal_form"] == "ru_llc"
    assert data["entity_name"] == "ООО «Ромашка»"
    assert data["tax_id"] == "7707083893"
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
    assert data["legal_form"] == "ru_ip"
    assert data["tax_id"] == "500100732259"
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


async def test_upsert_legal_entity_profile_rejects_invalid_tax_id(test_client, auth_headers):
    bad_payload = {**_VALID_LLC_PAYLOAD, "tax_id": "123"}
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=bad_payload,
        headers=auth_headers,
    )

    assert response.status_code == 422
    body = response.json()
    # Backend wraps validation errors; the message must surface the Russian
    # copy so the frontend can render it inline next to the tax-id field.
    payload = body.get("error") or body
    flattened = str(payload)
    assert "Налоговый ID должен содержать ровно 10 цифр" in flattened


async def test_upsert_legal_entity_profile_rejects_kpp_for_ip(test_client, auth_headers):
    bad_payload = {**_VALID_IP_PAYLOAD, "kpp": "770701001"}
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=bad_payload,
        headers=auth_headers,
    )

    assert response.status_code == 422
    payload = response.json().get("error") or response.json()
    assert "КПП применим только для российских юридических лиц" in str(payload)


async def test_upsert_legal_entity_profile_rejects_country_mismatch(test_client, auth_headers):
    # test_user's workspace defaults to RU; a BY form must be rejected with 400.
    bad_payload = {
        "legal_form": "by_llc",
        "entity_name": "ООО Ромашка",
        "tax_id": "123456789",
        "legal_address": "г. Минск, пр. Незалежнасцi, д. 1",
        "contact_email": "billing@romashka.by",
    }
    response = await test_client.patch(
        "/workspace/legal-entity-profile",
        json=bad_payload,
        headers=auth_headers,
    )

    assert response.status_code == 400
    assert "не соответствует стране" in str(response.json())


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
        assert call_kwargs["tax_id"] == "7707083893"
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


@pytest.mark.parametrize(
    "method, path, role, json_body",
    [
        ("patch", "/workspace", WorkspaceRoleEnum.MEMBER, {"name": "Hacked"}),
        ("post", "/workspace/invites", WorkspaceRoleEnum.MEMBER, {"role": "member"}),
        ("get", "/workspace/legal-entity-profile", WorkspaceRoleEnum.MEMBER, None),
        ("patch", "/workspace/legal-entity-profile", WorkspaceRoleEnum.ADMIN, _VALID_LLC_PAYLOAD),
        ("post", "/workspace/request-invoice", WorkspaceRoleEnum.ADMIN, None),
    ],
    ids=[
        "update-workspace-as-member",
        "create-invite-as-member",
        "get-legal-entity-as-member",
        "upsert-legal-entity-as-admin",
        "request-invoice-as-admin",
    ],
)
async def test_workspace_endpoint_rejects_insufficient_role(
    test_client,
    test_user,
    member_in_workspace,
    auth_headers_for,
    method,
    path,
    role,
    json_body,
):
    user = await member_in_workspace(test_user.workspace_id, role)
    kwargs: dict[str, Any] = {"headers": auth_headers_for(user)}
    if json_body is not None:
        kwargs["json"] = json_body

    response = await getattr(test_client, method)(path, **kwargs)

    assert response.status_code == 403
