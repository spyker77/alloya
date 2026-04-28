import pytest

from src.enums.assistant import AgentRoleEnum


async def test_list_roles(test_client, auth_headers):
    response = await test_client.get("/roles", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert "roles" in data
    roles = data["roles"]

    assert len(roles) == len(AgentRoleEnum)

    for role in roles:
        assert "role" in role
        assert "name" in role
        assert "description" in role
        assert "default_auto_retry_enabled" in role
        assert isinstance(role["default_auto_retry_enabled"], bool)


async def test_list_roles_contains_expected_roles(test_client, auth_headers):
    response = await test_client.get("/roles", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    role_types = [r["role"] for r in data["roles"]]

    expected_roles = [
        AgentRoleEnum.REACTIVATION_AGENT.value,
        AgentRoleEnum.SALES_AGENT.value,
        AgentRoleEnum.SATISFACTION_AGENT.value,
        AgentRoleEnum.QUALIFICATION_AGENT.value,
        AgentRoleEnum.SUPPORT_AGENT.value,
        AgentRoleEnum.CUSTOM.value,
    ]

    for expected in expected_roles:
        assert expected in role_types


async def test_list_roles_unauthenticated(test_client):
    response = await test_client.get("/roles")

    assert response.status_code == 401


@pytest.mark.parametrize(
    "role_type,expected_name",
    [
        (AgentRoleEnum.REACTIVATION_AGENT, "Специалист по реактивации"),
        (AgentRoleEnum.SALES_AGENT, "Менеджер по продажам"),
        (AgentRoleEnum.SATISFACTION_AGENT, "Специалист по удовлетворённости"),
        (AgentRoleEnum.QUALIFICATION_AGENT, "Специалист по квалификации"),
        (AgentRoleEnum.SUPPORT_AGENT, "Специалист поддержки"),
        (AgentRoleEnum.CUSTOM, "Индивидуальный ассистент"),
    ],
)
async def test_get_role_by_type(test_client, auth_headers, role_type, expected_name):
    response = await test_client.get(f"/roles/{role_type.value}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert data["role"] == role_type.value
    assert data["name"] == expected_name
    assert "default_auto_retry_enabled" in data
    assert "default_enabled_builtin_tools" in data


async def test_get_role_invalid(test_client, auth_headers):
    response = await test_client.get("/roles/invalid_role", headers=auth_headers)

    assert response.status_code == 422


async def test_get_role_unauthenticated(test_client):
    response = await test_client.get(f"/roles/{AgentRoleEnum.REACTIVATION_AGENT.value}")

    assert response.status_code == 401


@pytest.mark.parametrize("role_type", list(AgentRoleEnum))
async def test_role_has_default_prompt(test_client, auth_headers, role_type):
    response = await test_client.get(f"/roles/{role_type.value}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert "default_prompt" in data
    assert len(data["default_prompt"]) > 0


@pytest.mark.parametrize("role_type", list(AgentRoleEnum))
async def test_role_has_default_first_message(test_client, auth_headers, role_type):
    response = await test_client.get(f"/roles/{role_type.value}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert "default_first_message" in data


@pytest.mark.parametrize("role_type", list(AgentRoleEnum))
async def test_role_has_auto_retry_defaults(test_client, auth_headers, role_type):
    response = await test_client.get(f"/roles/{role_type.value}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()

    assert isinstance(data["default_auto_retry_enabled"], bool)
    assert isinstance(data["default_max_retry_attempts"], int)
    assert isinstance(data["default_retry_delay_minutes"], int)

    # CUSTOM and SUPPORT_AGENT (inbound-only) default to retry disabled.
    if role_type in (AgentRoleEnum.CUSTOM, AgentRoleEnum.SUPPORT_AGENT):
        assert data["default_auto_retry_enabled"] is False
    else:
        assert data["default_auto_retry_enabled"] is True
