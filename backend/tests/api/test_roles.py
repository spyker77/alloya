import pytest
from sqlalchemy import select

from src.enums.assistant import AgentRoleEnum
from src.models.assistant import Assistant
from src.schemas.role_config import ROLE_CONFIGS
from src.services.call import CallService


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


async def test_every_role_default_reaches_saved_and_effective_configuration_without_granting_tools(
    test_client,
    auth_headers,
    assistant_payload,
    test_user,
    db_session,
):
    response = await test_client.get("/roles", headers=auth_headers)
    assert response.status_code == 200
    defaults = response.json()["roles"]
    assert {item["role"] for item in defaults} == {role.value for role in AgentRoleEnum}
    for item in defaults:
        role = AgentRoleEnum(item["role"])
        expected = ROLE_CONFIGS[role]
        payload = {
            **assistant_payload(),
            "name": f"Template {role.value}",
            "role_type": role.value,
            "system_prompt": item["default_prompt"],
            "first_message": item["default_first_message"],
            "first_message_mode": item["default_first_message_mode"],
            "voice": item["default_voice"],
            "amplua": item["default_amplua"],
            "enabled_builtin_tools": item["default_enabled_builtin_tools"],
            "enabled_integration_connection_ids": [],
            "enabled_mcp_connection_ids": [],
            "recording_enabled": False,
        }
        created = await test_client.post("/assistants", json=payload, headers=auth_headers)
        assert created.status_code == 201, created.text
        saved = await db_session.scalar(select(Assistant).where(Assistant.name == payload["name"]))
        config = await CallService(db_session).load_assistant_config(saved.id, test_user.workspace_id)
        assert saved.system_prompt == config.raw_system_prompt == expected.default_prompt
        assert saved.role_type == config.role_type == role
        assert saved.first_message == config.first_message == expected.default_first_message
        assert saved.first_message_mode == config.first_message_mode == expected.default_first_message_mode
        assert saved.voice == config.voice == expected.default_voice
        assert saved.amplua == config.amplua == expected.default_amplua
        assert saved.enabled_builtin_tools == config.enabled_builtin_tools == []
        assert config.enabled_integration_connection_ids == config.enabled_mcp_connection_ids == []
        changed = await test_client.patch(
            f"/assistants/{saved.id}",
            json={"role_type": AgentRoleEnum.CUSTOM.value},
            headers=auth_headers,
        )
        assert changed.status_code == 200, changed.text
        for field in ("system_prompt", "first_message", "voice", "amplua", "enabled_builtin_tools"):
            assert changed.json()[field] == payload[field]
