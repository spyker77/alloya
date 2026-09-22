import io
from datetime import UTC, datetime
from unittest.mock import AsyncMock, call
from uuid import uuid4

import pytest
from PIL import Image

from src.enums.assistant import (
    AgentRoleEnum,
    AssistantGuidelineStatusEnum,
    FirstMessageModeEnum,
    YandexAmpluaEnum,
    YandexVoiceEnum,
)
from src.enums.common import WorkspaceRoleEnum
from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.infrastructure.rate_limiter import RateLimiter
from src.infrastructure.storage import get_file
from src.integrations.bitrix24.provider import SPEC as BITRIX24_SPEC
from src.integrations.crypto import get_default_crypto
from src.models.assistant import Assistant as AssistantModel
from src.models.assistant_guideline import AssistantGuideline
from src.models.integration import IntegrationConnection
from src.models.mcp import McpConnection
from src.schemas.assistant import MAX_TRANSCRIPT_EMAIL_RECIPIENTS
from src.services.assistant import MAX_AVATAR_SIZE, AssistantService


@pytest.fixture
async def capability_connections(
    db_session,
    test_user,
    create_test_user,
    integration_crypto_keys,
    assistant_update_provider_mocks,
):
    other_user = await create_test_user()
    ciphertext, version = get_default_crypto().encrypt({})
    native = IntegrationConnection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.BITRIX24,
        display_name="CRM",
        external_account_id="capabilities-crm",
        auth_type=IntegrationAuthTypeEnum.WEBHOOK_URL,
        encrypted_credentials=ciphertext,
        encryption_key_version=version,
        status=IntegrationStatusEnum.ACTIVE,
        config={},
    )
    servers = [
        McpConnection(
            workspace_id=owner.workspace_id,
            display_name=label,
            server_url=f"https://{label}.example.com/mcp",
            transport=McpTransportEnum.STREAMABLE_HTTP,
            auth_type=McpAuthTypeEnum.NONE,
            encrypted_credentials=ciphertext,
            encryption_key_version=version,
        )
        for owner, label in ((test_user, "mine"), (other_user, "foreign"))
    ]
    db_session.add_all([native, *servers])
    await db_session.commit()
    return servers[0], other_user


async def test_capabilities_rejects_foreign_workspace_before_discovery(
    test_client,
    auth_headers,
    create_assistant,
    capability_connections,
    monkeypatch,
):
    _server, other_user = capability_connections
    assistant = await create_assistant(owner=other_user)
    external = AsyncMock()
    limiter = AsyncMock(return_value=(True, 0.0))
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", lambda: external)
    monkeypatch.setattr(RateLimiter, "acquire", limiter)

    for assistant_id in (assistant.id, uuid4()):
        response = await test_client.get(f"/assistants/{assistant_id}/capabilities", headers=auth_headers)
        assert response.status_code == 404
        assert response.json()["error"]["message"] == "Ассистент не найден"
    external.discover_tools.assert_not_awaited()
    limiter.assert_not_awaited()


async def test_capabilities_viewer_sees_exact_saved_allowlists_without_holding_request_transaction(
    test_client,
    test_user,
    auth_headers_for,
    member_in_workspace,
    create_assistant,
    capability_connections,
    db_session,
    fresh_session_db,
    monkeypatch,
):
    server, _other_user = capability_connections
    viewer = await member_in_workspace(test_user.workspace_id, WorkspaceRoleEnum.VIEWER)
    discovered = [
        {"name": "lookup", "description": "Проверить запись", "annotations": {"read_only": True}},
        {"name": "create", "description": "Создать запись", "annotations": {"read_only": False}},
        {"name": "unclassified", "description": "Действие без классификации"},
    ]

    async def discover(server_url, transport, headers, timeout):
        assert not db_session.in_transaction()
        assert server_url == server.server_url
        assert transport == server.transport
        assert headers == {}
        return discovered

    external = AsyncMock()
    external.discover_tools.side_effect = discover
    limiter = AsyncMock(return_value=(True, 0.0))
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", lambda: external)
    monkeypatch.setattr(RateLimiter, "acquire", limiter)
    native_tools = [
        {"name": tool.name, "description": tool.description, "writes_external": tool.writes_external}
        for tool in BITRIX24_SPEC.tools
    ]
    mcp_tools = [
        {
            "name": f"mcp_{server.id.hex[:8]}_{tool['name']}",
            "description": tool["description"],
            "writes_external": writes,
        }
        for tool, writes in zip(discovered, (False, True, None), strict=True)
    ]
    for native_allowlist, mcp_allowlist in ((None, None), ([], None), (None, []), ([], [])):
        assistant = await create_assistant(
            enabled_integration_connection_ids=native_allowlist,
            enabled_mcp_connection_ids=mcp_allowlist,
        )
        before = external.discover_tools.await_count
        response = await test_client.get(f"/assistants/{assistant.id}/capabilities", headers=auth_headers_for(viewer))
        assert response.status_code == 200
        expected = (native_tools if native_allowlist is None else []) + (mcp_tools if mcp_allowlist is None else [])
        body = response.json()
        assert sorted(body["tools"], key=lambda tool: tool["name"]) == sorted(expected, key=lambda tool: tool["name"])
        assert body["issues"] == []
        assert external.discover_tools.await_count == before + int(mcp_allowlist is None)
    assert limiter.await_args_list == [call(f"capabilities:{test_user.workspace_id}", rate=1 / 15, capacity=3)] * 4


async def test_capabilities_rate_limit_returns_retry_after_without_discovery(
    test_client,
    auth_headers,
    test_user,
    create_assistant,
    capability_connections,
    monkeypatch,
):
    assistant = await create_assistant()
    external = AsyncMock()
    limiter = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.tool_dispatch.get_mcp_client_service", lambda: external)
    monkeypatch.setattr(RateLimiter, "acquire", limiter)

    for retry_after, header in ((0.0, "1"), (1.2, "2")):
        limiter.return_value = (False, retry_after)
        response = await test_client.get(f"/assistants/{assistant.id}/capabilities", headers=auth_headers)
        assert response.status_code == 429
        assert response.headers["Retry-After"] == header
        assert response.json()["error"]["message"] == "Проверка уже выполнялась недавно — попробуйте чуть позже"
    external.discover_tools.assert_not_awaited()
    limiter.assert_awaited_with(f"capabilities:{test_user.workspace_id}", rate=1 / 15, capacity=3)


@pytest.mark.parametrize("length", [400, 450, 500])
async def test_history_preserves_long_historical_evidence(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_assistant,
    length,
):
    assistant = await create_assistant()
    evidence = "а" * length
    db_session.add(
        AssistantGuideline(
            workspace_id=test_user.workspace_id,
            assistant_id=assistant.id,
            guideline="Уточняй удобное время звонка",
            reason="Собеседник был занят",
            excerpt_turns=[{"speaker": "caller", "text": evidence}],
        )
    )
    await db_session.commit()

    response = await test_client.get(f"/assistants/{assistant.id}/guidelines", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["items"][0]["excerpt_turns"] == [{"speaker": "caller", "text": evidence}]


async def test_editing_the_base_prompt_keeps_the_learned_rules_applied(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_assistant,
):
    assistant = await create_assistant()
    for text in ("Уточняй удобное время звонка", "Признавай неудобство клиента"):
        db_session.add(
            AssistantGuideline(
                workspace_id=test_user.workspace_id,
                assistant_id=assistant.id,
                guideline=text,
                reason="из звонка",
                excerpt_turns=[{"speaker": "caller", "text": "…"}],
            )
        )
    await db_session.commit()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        headers=auth_headers,
        json={"system_prompt": "Ты — ассистент стоматологии. Записывай пациентов."},
    )

    assert response.status_code == 200
    await db_session.refresh(assistant)
    assert assistant.enhanced_system_prompt is not None
    assert "Записывай пациентов" in assistant.enhanced_system_prompt
    assert "Уточняй удобное время звонка" in assistant.enhanced_system_prompt
    assert "Признавай неудобство клиента" in assistant.enhanced_system_prompt


async def test_editing_the_base_prompt_of_an_assistant_with_no_rules_leaves_no_enhanced_prompt(
    test_client,
    auth_headers,
    db_session,
    create_assistant,
):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        headers=auth_headers,
        json={"system_prompt": "Ты — ассистент салона."},
    )

    assert response.status_code == 200
    await db_session.refresh(assistant)
    assert assistant.enhanced_system_prompt is None


async def test_create_assistant(test_client, auth_headers, assistant_payload):
    data = assistant_payload(
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    # Assert ALL fields are returned correctly.
    assert result["id"] is not None
    assert result["name"] == data["name"]
    assert result["system_prompt"] == data["system_prompt"]
    assert result["voice"] == data["voice"]
    assert result["first_message"] == "Hello!"
    assert result["first_message_mode"] == "assistant-speaks-first"


async def test_transcript_recipients_round_trip_and_reject_invalid_batches(
    test_client,
    auth_headers,
    assistant_payload,
    db_session,
    assistant_update_provider_mocks,
):
    recipients = ["reception@example.com", "manager@example.com"]
    data = assistant_payload(transcript_email_recipients=[" reception@EXAMPLE.com ", recipients[1], recipients[0]])
    created = await test_client.post("/assistants", json=data, headers=auth_headers)
    assert created.status_code == 201
    assistant_id = created.json()["id"]
    assert created.json()["transcript_email_recipients"] == recipients
    url = f"/assistants/{assistant_id}"

    too_many = [f"recipient-{index}@example.com" for index in range(MAX_TRANSCRIPT_EMAIL_RECIPIENTS + 1)]
    for invalid in ([recipients[0], "not-an-address"], ["first@example.com,second@example.com"], None, too_many):
        update = await test_client.patch(url, json={"transcript_email_recipients": invalid}, headers=auth_headers)
        assert update.status_code == 422
        data["transcript_email_recipients"] = invalid
        assert (await test_client.post("/assistants", json=data, headers=auth_headers)).status_code == 422
        saved = await test_client.get(url, headers=auth_headers)
        assert saved.json()["transcript_email_recipients"] == recipients

    for next_recipients in (too_many[:-1], [recipients[1]], []):
        update = await test_client.patch(
            url,
            json={"transcript_email_recipients": next_recipients},
            headers=auth_headers,
        )
        assert update.status_code == 200
        db_session.expire_all()
        saved = await test_client.get(url, headers=auth_headers)
        assert saved.json()["transcript_email_recipients"] == next_recipients


async def test_create_assistant_duplicate_name(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    data = {
        "name": assistant.name,
        "system_prompt": "Different prompt",
        "voice": YandexVoiceEnum.MARINA.value,
        "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST.value,
        "recording_enabled": True,
        "recording_consent_message": "This call is recorded.",
    }

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 409
    assert "уже существует" in response.json()["error"]["message"].lower()


async def test_create_assistant_same_name_different_users(
    test_client,
    create_test_user,
    create_assistant,
    auth_headers_for,
):
    assistant = await create_assistant(name="Shared Name")
    other_user = await create_test_user()
    headers = auth_headers_for(other_user)
    data = {
        "name": "Shared Name",
        "system_prompt": "Different user prompt",
        "voice": YandexVoiceEnum.MARINA.value,
        "first_message_mode": FirstMessageModeEnum.USER_SPEAKS_FIRST.value,
        "recording_enabled": True,
        "recording_consent_message": "This call is recorded.",
    }

    response = await test_client.post("/assistants", json=data, headers=headers)

    assert response.status_code == 201
    assert response.json()["id"] != str(assistant.id)


async def test_list_assistant_calls(test_client, auth_headers, create_assistant, create_call):
    assistant = await create_assistant()
    other_assistant = await create_assistant()

    await create_call(assistant_id=assistant.id)
    await create_call(assistant_id=assistant.id)
    await create_call(assistant_id=other_assistant.id)

    response = await test_client.get(f"/assistants/{assistant.id}/calls", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert len(data["items"]) == 2
    assert all(item["assistant_id"] == str(assistant.id) for item in data["items"])


async def test_list_assistant_calls_pagination(test_client, auth_headers, create_assistant, create_call):
    assistant = await create_assistant()
    for _ in range(3):
        await create_call(assistant_id=assistant.id)

    response = await test_client.get(f"/assistants/{assistant.id}/calls?page=1&page_size=2", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 3
    assert len(data["items"]) == 2
    assert data["page"] == 1
    assert data["page_size"] == 2


async def test_list_assistant_guidelines_is_a_newest_first_audit_trail(
    test_client,
    auth_headers,
    create_assistant,
    create_call,
    test_user,
    db_session,
):
    assistant = await create_assistant()
    source_call = await create_call(assistant_id=assistant.id)
    older = AssistantGuideline(
        workspace_id=test_user.workspace_id,
        assistant_id=assistant.id,
        source_call_id=source_call.id,
        guideline="Сначала уточни удобное время разговора.",
        reason="Собеседник несколько раз сказал, что торопится.",
        excerpt_turns=[{"speaker": "caller", "text": "Я сейчас очень спешу."}],
        status=AssistantGuidelineStatusEnum.REVERTED,
        created_at=datetime(2026, 8, 1, tzinfo=UTC),
    )
    newer = AssistantGuideline(
        workspace_id=test_user.workspace_id,
        assistant_id=assistant.id,
        source_call_id=source_call.id,
        guideline="Повтори исправленную дату перед подтверждением.",
        reason="После исправления ассистент подтвердил старую дату.",
        excerpt_turns=[
            {"speaker": "caller", "text": "Нет, всё-таки в понедельник."},
            {"speaker": "assistant", "text": "Записал на понедельник."},
        ],
        status=AssistantGuidelineStatusEnum.ACTIVE,
        created_at=datetime(2026, 8, 2, tzinfo=UTC),
    )
    db_session.add_all([older, newer])
    await db_session.commit()

    response = await test_client.get(
        f"/assistants/{assistant.id}/guidelines?page=1&page_size=1",
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 1
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["id"] == str(newer.id)
    assert item["guideline"] == newer.guideline
    assert item["reason"] == newer.reason
    assert item["excerpt_turns"] == newer.excerpt_turns
    assert item["status"] == "active"
    assert item["source_call_id"] == str(source_call.id)
    assert datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")) == newer.created_at
    assert item["updated_at"]
    assert body["counts"] == {"active": 1, "reverted": 1}


async def test_list_assistant_guidelines_filters_by_status_but_counts_the_whole_journal(
    test_client,
    auth_headers,
    create_assistant,
    test_user,
    db_session,
):
    assistant = await create_assistant()
    statuses = [
        AssistantGuidelineStatusEnum.ACTIVE,
        AssistantGuidelineStatusEnum.ACTIVE,
        AssistantGuidelineStatusEnum.REVERTED,
        AssistantGuidelineStatusEnum.REVERTED,
    ]
    db_session.add_all(
        AssistantGuideline(
            workspace_id=test_user.workspace_id,
            assistant_id=assistant.id,
            source_call_id=None,
            guideline=f"Правило {index}.",
            reason="Проверка фильтра.",
            excerpt_turns=[{"speaker": "caller", "text": "Проверка."}],
            status=guideline_status,
            created_at=datetime(2026, 8, 1 + index, tzinfo=UTC),
        )
        for index, guideline_status in enumerate(statuses)
    )
    await db_session.commit()

    response = await test_client.get(
        f"/assistants/{assistant.id}/guidelines?status=reverted",
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert [item["status"] for item in body["items"]] == ["reverted", "reverted"]
    assert body["total"] == 2
    assert body["counts"] == {"active": 2, "reverted": 2}


async def test_get_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(first_message="Test greeting")

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    # Assert ALL important fields are returned.
    assert data["id"] == str(assistant.id)
    assert data["name"] == assistant.name
    assert data["system_prompt"] == assistant.system_prompt
    assert data["voice"] == assistant.voice
    assert data["first_message"] == "Test greeting"


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/assistants/{id}"),
        ("PATCH", "/assistants/{id}"),
        ("DELETE", "/assistants/{id}"),
        ("GET", "/assistants/{id}/calls"),
        ("GET", "/assistants/{id}/guidelines"),
        ("POST", "/assistants/{id}/clone"),
    ],
    ids=["get", "update", "delete", "list-calls", "list-guidelines", "clone"],
)
async def test_not_found(test_client, auth_headers, method, path):
    url = path.format(id=uuid4())
    kwargs = {"headers": auth_headers}
    if method == "PATCH":
        kwargs["json"] = {"name": "Ghost"}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/assistants/{id}"),
        ("PATCH", "/assistants/{id}"),
        ("GET", "/assistants/{id}/calls"),
        ("GET", "/assistants/{id}/guidelines"),
    ],
    ids=["get", "update", "list-calls", "list-guidelines"],
)
async def test_wrong_workspace(test_client, auth_headers, create_test_user, create_assistant, method, path):
    other_user = await create_test_user()
    assistant = await create_assistant(owner=other_user)
    url = path.format(id=assistant.id)
    kwargs = {"headers": auth_headers}
    if method == "PATCH":
        kwargs["json"] = {"name": "Hacked"}

    response = await getattr(test_client, method.lower())(url, **kwargs)

    assert response.status_code == 404


async def test_delete_assistant_wrong_user(
    test_client,
    auth_headers,
    create_test_user,
    create_assistant,
    db_session,
):
    assistant_service = AssistantService(db_session)
    other_user = await create_test_user()
    assistant = await create_assistant(owner=other_user)

    response = await test_client.delete(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 404

    existing = await assistant_service.get_assistant_by_id(assistant.id, other_user.workspace_id)
    assert existing is not None


async def test_update_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    update_data = {"name": "Updated Name", "system_prompt": "Updated prompt"}

    response = await test_client.patch(f"/assistants/{assistant.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Updated Name"
    assert data["system_prompt"] == "Updated prompt"


async def test_update_assistant_partial(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(name="Original Name")
    update_data = {"voice": YandexVoiceEnum.DASHA.value}

    response = await test_client.patch(f"/assistants/{assistant.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Original Name"
    assert data["voice"] == YandexVoiceEnum.DASHA.value


@pytest.mark.parametrize("field", ["name", "recording_enabled"])  # VARCHAR, BOOLEAN — one per shape
async def test_update_assistant_explicit_null_returns_422(test_client, auth_headers, create_assistant, field):
    assistant = await create_assistant()

    response = await test_client.patch(f"/assistants/{assistant.id}", json={field: None}, headers=auth_headers)

    assert response.status_code == 422


async def test_create_incompatible_voice_amplua_returns_422(test_client, auth_headers, assistant_payload):
    data = assistant_payload(voice=YandexVoiceEnum.ZAHAR.value, amplua=YandexAmpluaEnum.WHISPER.value)
    response = await test_client.post("/assistants", json=data, headers=auth_headers)
    assert response.status_code == 422


async def test_update_amplua_only_incompatible_returns_422(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(voice=YandexVoiceEnum.ZAHAR.value, amplua=YandexAmpluaEnum.NEUTRAL.value)
    response = await test_client.patch(
        f"/assistants/{assistant.id}", json={"amplua": YandexAmpluaEnum.WHISPER.value}, headers=auth_headers
    )
    assert response.status_code == 422


async def test_update_assistant_same_name(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(name="My Assistant")
    update_data = {"name": "My Assistant", "voice": YandexVoiceEnum.DASHA.value}

    response = await test_client.patch(f"/assistants/{assistant.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["voice"] == YandexVoiceEnum.DASHA.value


async def test_update_assistant_duplicate_name(test_client, auth_headers, create_assistant):
    await create_assistant(name="First Assistant")
    assistant2 = await create_assistant(name="Second Assistant")
    update_data = {"name": "First Assistant"}

    response = await test_client.patch(f"/assistants/{assistant2.id}", json=update_data, headers=auth_headers)

    assert response.status_code == 409
    assert "уже существует" in response.json()["error"]["message"].lower()


async def test_delete_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.delete(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 204

    verify_response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)
    assert verify_response.status_code == 404


async def test_create_assistant_with_role(test_client, auth_headers, assistant_payload):
    data = assistant_payload(role_type=AgentRoleEnum.SALES_AGENT.value, forward_phone_number="+1234567890")

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["role_type"] == AgentRoleEnum.SALES_AGENT.value
    assert result["forward_phone_number"] == "+1234567890"


async def test_create_assistant_default_role(test_client, auth_headers, assistant_payload):
    data = assistant_payload()

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    # Should have the default role.
    assert result["role_type"] is not None


async def test_update_assistant_role(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(role_type=AgentRoleEnum.SUPPORT_AGENT)

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"role_type": AgentRoleEnum.SALES_AGENT.value},
        headers=auth_headers,
    )

    assert response.status_code == 200
    result = response.json()
    assert result["role_type"] == AgentRoleEnum.SALES_AGENT.value


async def test_get_assistant_includes_role_fields(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(role_type=AgentRoleEnum.QUALIFICATION_AGENT)

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    result = response.json()
    assert "role_type" in result
    assert "forward_phone_number" in result
    assert result["role_type"] == AgentRoleEnum.QUALIFICATION_AGENT.value


async def test_list_assistants_includes_role(test_client, auth_headers, create_assistant):
    await create_assistant(role_type=AgentRoleEnum.SALES_AGENT)
    await create_assistant(role_type=AgentRoleEnum.REACTIVATION_AGENT)

    response = await test_client.get("/assistants", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    for item in data["items"]:
        assert "role_type" in item


async def test_clone_assistant(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
    )

    response = await test_client.post(f"/assistants/{assistant.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == f"{assistant.name} (clone)"
    assert data["id"] != str(assistant.id)
    assert data["system_prompt"] == assistant.system_prompt
    assert data["first_message"] == "Hello!"
    assert data["first_message_mode"] == "assistant-speaks-first"


async def test_clone_assistant_duplicate_name(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(name="Bot")
    await create_assistant(name="Bot (clone)")

    response = await test_client.post(f"/assistants/{assistant.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    assert response.json()["name"] == "Bot (clone 2)"


async def test_create_assistant_with_recording_consent(test_client, auth_headers, assistant_payload):
    data = assistant_payload(recording_consent_message="Dieser Anruf wird aufgezeichnet.")

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["recording_enabled"] is True
    assert result["recording_consent_message"] == "Dieser Anruf wird aufgezeichnet."


async def test_create_assistant_recording_enabled_requires_consent_message(
    test_client,
    auth_headers,
    assistant_payload,
):
    data = assistant_payload(recording_enabled=True, recording_consent_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 422


async def test_create_assistant_recording_disabled_no_consent_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(recording_enabled=False, recording_consent_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["recording_enabled"] is False
    assert result["recording_consent_message"] is None


async def test_update_assistant_recording_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"recording_consent_message": "This call is being recorded."},
        headers=auth_headers,
    )

    assert response.status_code == 200
    result = response.json()
    assert result["recording_consent_message"] == "This call is being recorded."


async def test_get_assistant_includes_recording_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(recording_consent_message="Recorded for QA.")

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    result = response.json()
    assert result["recording_consent_message"] == "Recorded for QA."


async def test_clone_assistant_preserves_recording_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant(recording_consent_message="Custom consent message.")

    response = await test_client.post(f"/assistants/{assistant.id}/clone", headers=auth_headers)

    assert response.status_code == 201
    result = response.json()
    assert result["recording_consent_message"] == "Custom consent message."


async def test_create_assistant_greeting_enabled_without_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST.value, first_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 422
    assert "укажите первую реплику" in str(response.json()).lower()


async def test_create_assistant_greeting_enabled_with_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(
        first_message_mode=FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST.value,
        first_message="Hello! How can I help?",
    )

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    assert response.json()["first_message"] == "Hello! How can I help?"
    assert response.json()["first_message_mode"] == "assistant-speaks-first"


async def test_create_assistant_greeting_disabled_without_message(test_client, auth_headers, assistant_payload):
    data = assistant_payload(first_message_mode=FirstMessageModeEnum.USER_SPEAKS_FIRST.value, first_message=None)

    response = await test_client.post("/assistants", json=data, headers=auth_headers)

    assert response.status_code == 201
    assert response.json()["first_message"] is None


async def test_update_assistant_greeting_enabled_without_message(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"first_message_mode": FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST.value, "first_message": None},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert "укажите первую реплику" in str(response.json()).lower()


async def test_update_assistant_recording_enabled_without_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"recording_enabled": True, "recording_consent_message": None},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert "укажите текст предупреждения о записи" in str(response.json()).lower()


async def test_update_assistant_recording_disabled_without_consent(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.patch(
        f"/assistants/{assistant.id}",
        json={"recording_enabled": False, "recording_consent_message": None},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.json()["recording_enabled"] is False


async def test_get_assistant_leaderboard(test_client, auth_headers, create_assistant, create_call):
    assistant1 = await create_assistant(name="Assistant 1")
    assistant2 = await create_assistant(name="Assistant 2")

    # Create calls for each assistant.
    await create_call(assistant_id=assistant1.id)
    await create_call(assistant_id=assistant2.id)

    response = await test_client.get("/assistants/leaderboard", headers=auth_headers)

    assert response.status_code == 200
    data = response.json()
    # Verify the leaderboard structure.
    assert "busiest" in data
    assert "fastest_resolver" in data
    assert "most_cost_effective" in data


def _make_png(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (120, 180, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


# A real PNG payload — cached at module load so the many avatar tests
# below don't each pay for PNG encoding.
_FAKE_PNG = _make_png()


async def test_upload_avatar_success(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(assistant.id)
    assert body["avatar_url"] is not None
    assert body["avatar_url"].startswith("http")
    assert "Signature" in body["avatar_url"]  # presigned


async def test_upload_avatar_rejects_unsupported_mime(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.gif", b"GIF89a" + b"x" * 16, "image/gif")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "Неподдерживаемый тип аватара" in response.json()["error"]["message"]


async def test_upload_avatar_rejects_empty_file(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", b"", "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "пуст" in response.json()["error"]["message"].lower()


async def test_upload_avatar_rejects_oversized_file(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", b"x" * (MAX_AVATAR_SIZE + 1), "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "слишком большой" in response.json()["error"]["message"].lower()


async def test_upload_avatar_rejects_undecodable_bytes(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    # Bytes that claim to be PNG but can't decode — mime header matches the
    # allowlist so we get past the content-type check, but normalize_avatar
    # raises ValueError when Pillow tries to open them.
    files = {"file": ("avatar.png", b"not a real png" + b"\x00" * 32, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 400
    assert "изображение" in response.json()["error"]["message"].lower()


async def test_upload_avatar_normalizes_to_webp(test_client, auth_headers, create_assistant, db_session):
    # Upload a PNG — the stored key should end in .webp.
    assistant = await create_assistant()
    files = {"file": ("portrait.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 200
    key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert key is not None
    assert key.endswith(".webp")


async def test_upload_avatar_assistant_not_found(test_client, auth_headers):
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{uuid4()}/avatar", files=files, headers=auth_headers)

    assert response.status_code == 404


async def test_upload_avatar_wrong_workspace(test_client, create_test_user, create_assistant, auth_headers_for):
    assistant = await create_assistant()
    other_user = await create_test_user()
    headers = auth_headers_for(other_user)
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=headers)

    assert response.status_code == 404


async def test_upload_avatar_unauthenticated(test_client, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("avatar.png", _FAKE_PNG, "image/png")}

    response = await test_client.post(f"/assistants/{assistant.id}/avatar", files=files)

    assert response.status_code == 401


async def test_upload_avatar_replaces_previous(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()

    first = {"file": ("a.png", _FAKE_PNG, "image/png")}
    r1 = await test_client.post(f"/assistants/{assistant.id}/avatar", files=first, headers=auth_headers)
    assert r1.status_code == 200
    first_key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert first_key is not None

    # Use a real WebP this time — the pipeline actually decodes and re-encodes.
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (200, 100, 50)).save(buf, format="WEBP")
    second = {"file": ("b.webp", buf.getvalue(), "image/webp")}
    r2 = await test_client.post(f"/assistants/{assistant.id}/avatar", files=second, headers=auth_headers)
    assert r2.status_code == 200

    await db_session.refresh(await db_session.get(AssistantModel, assistant.id))
    second_key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert second_key != first_key
    assert second_key.endswith(".webp")

    # Previous object should be gone.
    assert await get_file(first_key) is None


async def test_delete_avatar_clears_field(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()

    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)
    key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert key is not None

    response = await test_client.delete(f"/assistants/{assistant.id}/avatar", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["avatar_url"] is None
    await db_session.refresh(await db_session.get(AssistantModel, assistant.id))
    assert (await db_session.get(AssistantModel, assistant.id)).avatar_url is None
    # S3 object deleted too.
    assert await get_file(key) is None


async def test_delete_avatar_noop_when_none(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()

    response = await test_client.delete(f"/assistants/{assistant.id}/avatar", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["avatar_url"] is None


async def test_delete_avatar_not_found(test_client, auth_headers):
    response = await test_client.delete(f"/assistants/{uuid4()}/avatar", headers=auth_headers)

    assert response.status_code == 404


async def test_get_assistant_surfaces_avatar_url(test_client, auth_headers, create_assistant):
    assistant = await create_assistant()
    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)

    response = await test_client.get(f"/assistants/{assistant.id}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["avatar_url"] is not None


async def test_list_assistants_surfaces_avatar_urls(test_client, auth_headers, create_assistant):
    a1 = await create_assistant(name="With avatar")
    await create_assistant(name="Without avatar")

    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{a1.id}/avatar", files=files, headers=auth_headers)

    response = await test_client.get("/assistants", headers=auth_headers)

    assert response.status_code == 200
    items = {item["name"]: item["avatar_url"] for item in response.json()["items"]}
    assert items["With avatar"] is not None
    assert items["Without avatar"] is None


async def test_delete_assistant_cleans_up_avatar(test_client, auth_headers, create_assistant, db_session):
    assistant = await create_assistant()
    files = {"file": ("a.png", _FAKE_PNG, "image/png")}
    await test_client.post(f"/assistants/{assistant.id}/avatar", files=files, headers=auth_headers)
    key = (await db_session.get(AssistantModel, assistant.id)).avatar_url
    assert key is not None

    r = await test_client.delete(f"/assistants/{assistant.id}", headers=auth_headers)
    assert r.status_code == 204

    # S3 object cascaded with the row.
    assert await get_file(key) is None


async def test_reverting_a_learned_rule_takes_it_out_of_the_prompt_and_restoring_puts_it_back(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_assistant,
):
    assistant = await create_assistant()
    kept = AssistantGuideline(
        workspace_id=test_user.workspace_id,
        assistant_id=assistant.id,
        guideline="Всегда называй срок доставки",
        reason="Собеседник переспросил",
        excerpt_turns=[{"speaker": "caller", "text": "А когда привезёте?"}],
    )
    dropped = AssistantGuideline(
        workspace_id=test_user.workspace_id,
        assistant_id=assistant.id,
        guideline="Предлагай доставку курьером",
        reason="Собеседник отказался",
        excerpt_turns=[{"speaker": "caller", "text": "Не надо курьера"}],
    )
    db_session.add_all([kept, dropped])
    await db_session.commit()

    reverted = await test_client.patch(
        f"/assistants/{assistant.id}/guidelines/{dropped.id}",
        headers=auth_headers,
        json={"status": AssistantGuidelineStatusEnum.REVERTED},
    )

    assert reverted.status_code == 200
    assert reverted.json()["status"] == AssistantGuidelineStatusEnum.REVERTED
    await db_session.refresh(assistant)
    assert "Предлагай доставку курьером" not in assistant.enhanced_system_prompt
    assert "Всегда называй срок доставки" in assistant.enhanced_system_prompt

    restored = await test_client.patch(
        f"/assistants/{assistant.id}/guidelines/{dropped.id}",
        headers=auth_headers,
        json={"status": AssistantGuidelineStatusEnum.ACTIVE},
    )

    assert restored.status_code == 200
    await db_session.refresh(assistant)
    assert "Предлагай доставку курьером" in assistant.enhanced_system_prompt


async def test_the_counts_follow_a_reverted_rule_so_the_filter_can_actually_match(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_assistant,
):
    assistant = await create_assistant()
    guideline = AssistantGuideline(
        workspace_id=test_user.workspace_id,
        assistant_id=assistant.id,
        guideline="Уточняй адрес доставки",
        reason="Собеседник продиктовал улицу без дома",
        excerpt_turns=[{"speaker": "caller", "text": "Ленина"}],
    )
    db_session.add(guideline)
    await db_session.commit()

    await test_client.patch(
        f"/assistants/{assistant.id}/guidelines/{guideline.id}",
        headers=auth_headers,
        json={"status": AssistantGuidelineStatusEnum.REVERTED},
    )
    listed = await test_client.get(
        f"/assistants/{assistant.id}/guidelines?status={AssistantGuidelineStatusEnum.REVERTED}",
        headers=auth_headers,
    )

    assert listed.status_code == 200
    body = listed.json()
    assert body["counts"] == {"active": 0, "reverted": 1}
    assert [item["id"] for item in body["items"]] == [str(guideline.id)]


async def test_a_rule_from_another_workspace_is_not_reachable(
    test_client,
    auth_headers,
    db_session,
    create_assistant,
    create_test_user,
):
    assistant = await create_assistant()
    stranger = await create_test_user()
    theirs = AssistantGuideline(
        workspace_id=stranger.workspace_id,
        assistant_id=assistant.id,
        guideline="Чужое правило",
        reason="Чужой звонок",
        excerpt_turns=[{"speaker": "caller", "text": "Чужая реплика"}],
    )
    db_session.add(theirs)
    await db_session.commit()

    response = await test_client.patch(
        f"/assistants/{assistant.id}/guidelines/{theirs.id}",
        headers=auth_headers,
        json={"status": AssistantGuidelineStatusEnum.REVERTED},
    )

    assert response.status_code == 404
    await db_session.refresh(theirs)
    assert theirs.status == AssistantGuidelineStatusEnum.ACTIVE
