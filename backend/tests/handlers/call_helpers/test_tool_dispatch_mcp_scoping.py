from dataclasses import replace
from uuid import uuid4

import httpx2
import orjson
import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.handlers.call_helpers.readback import ReadbackEvidence
from src.handlers.call_helpers.test_mode import TEST_MARKER, mark_test_arguments
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.integrations import registry
from src.integrations.crypto import get_default_crypto
from src.integrations.iiko.client import IikoCloudClient
from src.integrations.iiko.tools import CREATE_GUEST
from src.models.mcp import McpConnection
from tests.handlers._tool_catalog import offer_integrations


async def _add(db_session, workspace_id, url: str) -> McpConnection:
    ciphertext, version = get_default_crypto().encrypt({"token": "secret"})
    connection = McpConnection(
        workspace_id=workspace_id,
        display_name=url,
        server_url=url,
        transport=McpTransportEnum.STREAMABLE_HTTP,
        auth_type=McpAuthTypeEnum.NONE,
        encrypted_credentials=ciphertext,
        encryption_key_version=version,
    )
    db_session.add(connection)
    await db_session.flush()
    return connection


def _dispatcher(config) -> ToolDispatcher:
    return ToolDispatcher(
        ctx=ToolContext(caller_direction=None, assistant_config=config, assistant_id=uuid4(), session_id="scoping")
    )


async def test_another_workspaces_server_is_never_loaded(
    db_session,
    test_user,
    create_test_user,
    assistant_config_factory,
    integration_crypto_keys,
):
    mine = await _add(db_session, test_user.workspace_id, "https://mine.example.com/mcp")
    stranger = await create_test_user()
    await _add(db_session, stranger.workspace_id, "https://theirs.example.com/mcp")

    dispatcher = _dispatcher(assistant_config_factory(workspace_id=test_user.workspace_id))
    loaded = await dispatcher._load_mcp_connections(dispatcher.ctx.assistant_config)

    assert [c.id for c in loaded] == [mine.id]


async def test_the_allowlist_narrows_to_the_named_servers(
    db_session,
    test_user,
    assistant_config_factory,
    integration_crypto_keys,
):
    await _add(db_session, test_user.workspace_id, "https://a.example.com/mcp")
    chosen = await _add(db_session, test_user.workspace_id, "https://b.example.com/mcp")

    dispatcher = _dispatcher(
        assistant_config_factory(
            workspace_id=test_user.workspace_id,
            enabled_mcp_connection_ids=[chosen.id],
        )
    )
    loaded = await dispatcher._load_mcp_connections(dispatcher.ctx.assistant_config)

    assert [c.id for c in loaded] == [chosen.id]


async def test_an_empty_allowlist_means_deny_all_not_allow_all(
    db_session,
    test_user,
    assistant_config_factory,
    integration_crypto_keys,
):
    await _add(db_session, test_user.workspace_id, "https://a.example.com/mcp")

    denied = _dispatcher(assistant_config_factory(workspace_id=test_user.workspace_id, enabled_mcp_connection_ids=[]))
    unset = _dispatcher(assistant_config_factory(workspace_id=test_user.workspace_id, enabled_mcp_connection_ids=None))

    assert await denied._load_mcp_connections(denied.ctx.assistant_config) == []
    assert len(await unset._load_mcp_connections(unset.ctx.assistant_config)) == 1


async def test_servers_load_in_a_stable_order(db_session, test_user, assistant_config_factory, integration_crypto_keys):
    first = await _add(db_session, test_user.workspace_id, "https://one.example.com/mcp")
    second = await _add(db_session, test_user.workspace_id, "https://two.example.com/mcp")

    dispatcher = _dispatcher(assistant_config_factory(workspace_id=test_user.workspace_id))
    loaded = await dispatcher._load_mcp_connections(dispatcher.ctx.assistant_config)

    assert [c.id for c in loaded] == [first.id, second.id]


def test_every_playground_write_can_actually_be_marked():
    writes = [
        (spec, t) for spec in registry.all_providers() for t in spec.tools if t.writes_external and not t.destructive
    ]
    assert writes

    unmarkable = []
    for _spec, tool in writes:
        properties = tool.parameters.get("properties") or {}
        sample = {name: "Иванов" if schema.get("type") == "string" else 1 for name, schema in properties.items()}
        marked = mark_test_arguments(sample, properties)
        if not any(isinstance(v, str) and TEST_MARKER in v for v in marked.values()):
            unmarkable.append(tool.name)

    assert not unmarkable


@pytest.mark.parametrize("test_mode", [True, False], ids=["playground", "live"])
@pytest.mark.parametrize("missing", ["name", "surname"], ids=["missing-name", "missing-surname"])
async def test_iiko_upsert_preserves_existing_guests_in_playground_at_dispatch(
    assistant_config_factory,
    patch_integration_client,
    monkeypatch,
    test_mode,
    missing,
):
    guest = {"id": "d53b7123-8c5a-4a24-a30c-f1a86c2f3ee1", "name": "Анна", "surname": "Иванова"}
    guest.pop(missing)
    before = dict(guest)
    requests = []

    def vendor(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.path.endswith("/access_token"):
            return httpx2.Response(200, json={"token": "test-token"})
        if request.url.path.endswith("/customer/info"):
            return httpx2.Response(200, json=dict(guest))
        if request.url.path.endswith("/customer/create_or_update"):
            body = orjson.loads(request.read())
            assert body["id"] == guest["id"]
            assert body["phone"] == "+70000000001"
            assert "consentStatus" not in body
            if "name" in body:
                guest["name"] = body["name"]
            if "surName" in body:
                guest["surname"] = body["surName"]
            return httpx2.Response(200, json={"id": guest["id"]})
        raise AssertionError(request.url.path)

    patch_integration_client(IikoCloudClient, vendor)
    config = assistant_config_factory(enabled_mcp_connection_ids=[])
    dispatcher = ToolDispatcher(
        ToolContext(config, config.assistant_id, "iiko-upsert", None, caller_phone="+70000000001", test_mode=test_mode)
    )
    await offer_integrations(dispatcher, [CREATE_GUEST], monkeypatch)
    dispatcher.integration_targets[CREATE_GUEST.name] = replace(
        dispatcher.integration_targets[CREATE_GUEST.name],
        config={"organization_id": "e023bf24-5a2c-4a14-82bf-7ba7f76aed10"},
        credentials={"api_key": "fixture", "app_id": "fixture-app", "client_secret": "fixture-secret"},
    )

    outcome = await dispatcher.execute_integration_tool(
        CREATE_GUEST.name,
        {"first_name": "Аня", "last_name": "Петрова"},
        dispatcher.generation,
        lambda: True,
        readback=lambda: ReadbackEvidence(None, ()),
    )

    if test_mode:
        assert outcome.status == IntegrationOutcomeStatusEnum.BLOCKED
        assert guest == before
        assert requests == []
        assert dispatcher.ledger.writes == 0
    else:
        assert outcome.status == IntegrationOutcomeStatusEnum.CONFIRMED
        assert outcome.external_ref == guest["id"]
        assert guest == {**before, missing: "Аня" if missing == "name" else "Петрова"}
        assert sum(path.endswith("/customer/create_or_update") for path in requests) == 1
        assert dispatcher.ledger.writes == 1
