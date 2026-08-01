from uuid import uuid4

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.handlers.call_helpers.test_mode import TEST_MARKER, mark_test_arguments
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.integrations import registry
from src.integrations.crypto import get_default_crypto
from src.models.mcp import McpConnection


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
        ctx=ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="scoping"),
        transcript=[],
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
    assert writes, "the registry is empty — this guard has stopped guarding"

    unmarkable = []
    for _spec, tool in writes:
        properties = tool.parameters.get("properties") or {}
        sample = {name: "Иванов" if schema.get("type") == "string" else 1 for name, schema in properties.items()}
        marked = mark_test_arguments(sample, properties)
        if not any(isinstance(v, str) and TEST_MARKER in v for v in marked.values()):
            unmarkable.append(tool.name)

    assert not unmarkable, f"write tools the playground cannot mark: {sorted(unmarkable)}"
