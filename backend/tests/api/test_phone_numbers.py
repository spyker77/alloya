from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from src.config import CONFIG
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import CallSignatureStatusEnum, CallSignatureTypeEnum
from src.infrastructure.numbers.exolve_branded_call import CallSignature


async def test_list_phone_numbers(test_client, auth_headers, create_phone_number):
    for i in range(3):
        await create_phone_number(phone_number=f"+141555512{i}")

    response = await test_client.get("/phone-numbers", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert "items" in data
    assert "total" in data
    assert data["total"] >= 3


async def test_list_phone_numbers_pagination(test_client, auth_headers, create_phone_number):
    for i in range(5):
        await create_phone_number(phone_number=f"+141555520{i}")

    response = await test_client.get("/phone-numbers?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] == 5
    assert data["page"] == 1
    assert data["page_size"] == 2


async def test_list_phone_numbers_workspace_isolation(
    test_client,
    create_test_user,
    create_phone_number,
    auth_headers_for,
):
    user1 = await create_test_user()
    user2 = await create_test_user()

    # User 1 has 2 phone numbers.
    await create_phone_number(owner=user1, phone_number="+14155553001")
    await create_phone_number(owner=user1, phone_number="+14155553002")

    # User 2 has 1 phone number.
    await create_phone_number(owner=user2, phone_number="+14155553003")

    headers1 = auth_headers_for(user1)
    headers2 = auth_headers_for(user2)

    response1 = await test_client.get("/phone-numbers", headers=headers1)
    response2 = await test_client.get("/phone-numbers", headers=headers2)

    assert response1.json()["total"] == 2
    assert response2.json()["total"] == 1


async def test_get_phone_number(test_client, auth_headers, create_phone_number, test_assistant):
    phone = await create_phone_number(
        phone_number="+14155554000",
        friendly_name="Test Phone",
        assistant_id=test_assistant.id,
    )

    response = await test_client.get(f"/phone-numbers/{phone.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(phone.id)
    assert data["phone_number"] == "+14155554000"
    assert data["friendly_name"] == "Test Phone"
    assert data["assistant_id"] == str(test_assistant.id)


async def test_get_phone_number_not_found(test_client, auth_headers):
    response = await test_client.get(f"/phone-numbers/{uuid4()}", headers=auth_headers)

    assert response.status_code == 404


async def test_get_phone_number_wrong_workspace(test_client, auth_headers, create_test_user, create_phone_number):
    other_user = await create_test_user()
    phone = await create_phone_number(owner=other_user, phone_number="+14155555000")

    response = await test_client.get(f"/phone-numbers/{phone.id}", headers=auth_headers)

    assert response.status_code == 404


async def test_update_phone_number_rejects_foreign_assistant(
    test_client,
    auth_headers,
    create_phone_number,
    create_assistant,
    create_test_user,
):
    phone = await create_phone_number(phone_number="+14155556000")
    foreign = await create_assistant(owner=await create_test_user())

    response = await test_client.patch(
        f"/phone-numbers/{phone.id}",
        json={"assistant_id": str(foreign.id)},
        headers=auth_headers,
    )

    assert response.status_code == 404


async def test_update_phone_number(test_client, auth_headers, create_phone_number, test_assistant):
    phone = await create_phone_number(phone_number="+14155556000", friendly_name="Original Name")

    update_data = {"friendly_name": "Updated Name", "assistant_id": str(test_assistant.id)}

    response = await test_client.patch(f"/phone-numbers/{phone.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["friendly_name"] == "Updated Name"
    assert data["assistant_id"] == str(test_assistant.id)
    assert data["phone_number"] == "+14155556000"


async def test_update_phone_number_partial(test_client, auth_headers, create_phone_number):
    phone = await create_phone_number(phone_number="+14155557000", friendly_name="Original")

    update_data = {"friendly_name": "Renamed"}

    response = await test_client.patch(f"/phone-numbers/{phone.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["friendly_name"] == "Renamed"


async def test_patch_does_not_accept_lifecycle_field(test_client, auth_headers, create_phone_number):
    phone = await create_phone_number(phone_number="+14155558000")

    response = await test_client.patch(
        f"/phone-numbers/{phone.id}",
        json={"is_active": False, "friendly_name": "still here"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["friendly_name"] == "still here"
    assert body["is_active"] is True
    assert body["status"] == "active"


async def test_update_phone_number_not_found(test_client, auth_headers):
    response = await test_client.patch(
        f"/phone-numbers/{uuid4()}", json={"friendly_name": "Ghost"}, headers=auth_headers
    )

    assert response.status_code == 404


async def test_update_phone_number_wrong_workspace(test_client, auth_headers, create_test_user, create_phone_number):
    other_user = await create_test_user()
    phone = await create_phone_number(owner=other_user, phone_number="+14155559000")

    response = await test_client.patch(
        f"/phone-numbers/{phone.id}", json={"friendly_name": "Hacked"}, headers=auth_headers
    )

    assert response.status_code == 404


async def test_delete_phone_number(test_client, create_test_user, create_phone_number, auth_headers_for):
    admin_user = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)
    phone = await create_phone_number(owner=admin_user, phone_number="+14155550001")
    phone_id = phone.id

    headers = auth_headers_for(admin_user)
    response = await test_client.delete(f"/phone-numbers/{phone_id}", headers=headers)

    assert response.status_code == 204

    # Verify deleted via API (fresh session).
    verify_response = await test_client.get(f"/phone-numbers/{phone_id}", headers=headers)
    assert verify_response.status_code == 404


async def test_delete_phone_number_requires_admin(
    test_client,
    create_test_user,
    create_phone_number,
    db_session,
    auth_headers_for,
):
    # Create a member user (not OWNER).
    member_user = await create_test_user(workspace_role=WorkspaceRoleEnum.MEMBER)

    phone = await create_phone_number(owner=member_user, phone_number="+14155550002")

    headers = auth_headers_for(member_user)
    response = await test_client.delete(f"/phone-numbers/{phone.id}", headers=headers)

    # Should fail - requires admin role.
    assert response.status_code == 403


async def test_delete_phone_number_not_found(test_client, create_test_user, auth_headers_for):
    admin_user = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)
    headers = auth_headers_for(admin_user)

    response = await test_client.delete(f"/phone-numbers/{uuid4()}", headers=headers)

    assert response.status_code == 404


async def test_delete_phone_number_wrong_workspace(
    test_client,
    create_test_user,
    create_phone_number,
    auth_headers_for,
):
    admin_user1 = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)
    admin_user2 = await create_test_user(workspace_role=WorkspaceRoleEnum.ADMIN)

    phone = await create_phone_number(owner=admin_user1, phone_number="+14155550003")
    phone_id = phone.id

    headers2 = auth_headers_for(admin_user2)
    response = await test_client.delete(f"/phone-numbers/{phone_id}", headers=headers2)

    assert response.status_code == 404

    # Verify not deleted via API (using admin_user1's auth).
    headers1 = auth_headers_for(admin_user1)
    verify_response = await test_client.get(f"/phone-numbers/{phone_id}", headers=headers1)
    assert verify_response.status_code == 200


async def test_list_phone_numbers_unauthenticated(test_client):
    response = await test_client.get("/phone-numbers")

    assert response.status_code == 401


async def test_register_external_number_creates_active_number(test_client, auth_headers, test_assistant):
    response = await test_client.post(
        "/phone-numbers/byoc/external",
        headers=auth_headers,
        json={"phone_number": "+74951234567", "assistant_id": str(test_assistant.id), "friendly_name": "Exolve test"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["provider"] == "livekit"
    assert data["status"] == "active"
    assert data["assistant_id"] == str(test_assistant.id)


async def test_register_external_number_rejects_duplicate(
    test_client,
    auth_headers,
    test_assistant,
    create_phone_number,
):
    existing = await create_phone_number(assistant_id=test_assistant.id)
    response = await test_client.post(
        "/phone-numbers/byoc/external",
        headers=auth_headers,
        json={"phone_number": existing.phone_number, "assistant_id": str(test_assistant.id)},
    )
    assert response.status_code == 409


async def test_call_signature_route_serves_the_platform_signature(test_client, auth_headers):
    signature = CallSignature(
        resource_id=500323,
        label="аллоя: услуги связи",
        type=CallSignatureTypeEnum.BASIC,
        status=CallSignatureStatusEnum.ACTIVE,
        mass_authorized=True,
        activated_at=datetime(2026, 7, 1, tzinfo=UTC),
    )
    with patch("src.api.phone_numbers.get_platform_call_signature", AsyncMock(return_value=signature)) as lookup:
        response = await test_client.get("/phone-numbers/call-signature", headers=auth_headers)

    assert response.status_code == 200
    assert lookup.await_args.args[0] == CONFIG.REGION.value  # the deployment's region picks the operator
    assert response.json() == {
        "label": "аллоя: услуги связи",
        "type": "basic",
        "status": "active",
        "mass_authorized": True,
        "activated_at": "2026-07-01T00:00:00Z",
    }


async def test_call_signature_route_is_null_when_the_feature_is_off(test_client, auth_headers):
    with patch("src.api.phone_numbers.get_platform_call_signature", AsyncMock(return_value=None)):
        response = await test_client.get("/phone-numbers/call-signature", headers=auth_headers)

    assert response.status_code == 200
    assert response.json() is None


async def test_call_signature_route_requires_authentication(test_client):
    response = await test_client.get("/phone-numbers/call-signature")

    assert response.status_code in (401, 403)
