import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import orjson
import pytest
from sqlalchemy import select

from src.ai.prompt_assembler import fence_tool_result
from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.enums.telephony import CallDirectionEnum, MessageKindEnum, SpeakerEnum
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.tool_classification import classify_tools
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.write_ledger import write_key
from src.infrastructure.db import db_context
from src.infrastructure.speechkit import SynthesizedSpeech
from src.integrations import registry
from src.integrations.base import IntegrationOutcome
from src.integrations.crypto import get_default_crypto
from src.models.integration import IntegrationConnection
from src.models.mcp import McpConnection
from src.models.message import Message
from src.schemas.call import AssistantConfig
from src.services.integration_state import set_connection_status
from tests.handlers._factories import make_call_handler, make_web_handler, native_response_created
from tests.handlers._parity import TEAM_LEG_IDS, TEAM_LEGS
from tests.handlers._replay import _lifecycle_audio, _lifecycle_done, _lifecycle_event
from tests.handlers._tool_catalog import offer_integrations

DISPATCH_MODULE = "src.handlers.call_helpers.tool_dispatch"
READ = "yclients_search_services"
WRITE = "yclients_book_appointment"
WRITE_ARGS = {"service_id": 42, "datetime": "2026-05-01T11:00:00", "phone": "+79991234567", "fullname": "Иван Иванов"}
WRITE_REQUEST = "Запишите Ивана Иванова на первое мая в 11:00, телефон +79991234567"


async def _offer(dispatcher, monkeypatch):
    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    return await offer_integrations(
        dispatcher,
        [tool for tool in spec.tools if tool.name in {READ, WRITE}],
        monkeypatch,
    )


async def test_catalog_binds_real_accounts_and_same_account_retries_share_one_receipt(
    db_session,
    test_user,
    assistant_config_factory,
    integration_crypto_keys,
    monkeypatch,
):
    encrypted, version = get_default_crypto().encrypt({"user_token": "fixture"})
    connections = [
        IntegrationConnection(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name=label,
            external_account_id=label,
            auth_type="static_token",
            encrypted_credentials=encrypted,
            encryption_key_version=version,
            config={"company_id": label},
            status=IntegrationStatusEnum.ACTIVE,
        )
        for label in ("account-a", "account-b")
    ]
    db_session.add_all(connections)
    await db_session.flush()
    config = assistant_config_factory(
        workspace_id=test_user.workspace_id,
        enabled_integration_connection_ids=[connections[0].id],
        enabled_mcp_connection_ids=[],
    )
    dispatcher = ToolDispatcher(
        ToolContext(config, config.assistant_id, "account-binding", None),
        [
            MessageInput(SpeakerEnum.CALLER, WRITE_REQUEST),
            MessageInput(
                speaker=SpeakerEnum.ASSISTANT,
                content="Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?",
            ),
        ],
    )
    effects = []

    async def execute(context, name, arguments):
        effects.append((context.connection_id, dict(context.config), dict(arguments)))
        return IntegrationOutcome.written("Запись сохранена", f"appointment-{context.config['company_id']}")

    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    monkeypatch.setitem(registry.PROVIDERS, IntegrationProviderEnum.YCLIENTS, replace(spec, executor=execute))
    monkeypatch.setattr(dispatcher, "check_knowledge", AsyncMock(return_value=False))
    results = []
    for connection in (connections[0], connections[1], connections[0]):
        config = config.model_copy(update={"enabled_integration_connection_ids": [connection.id]})
        dispatcher.retarget(replace(dispatcher.ctx, assistant_config=config))
        assert WRITE in {tool["name"] for tool in await dispatcher.build_tools()}
        results.append(
            await dispatcher.execute_integration_tool(WRITE, WRITE_ARGS, dispatcher.generation, lambda: True)
        )
    assert [result.external_ref for result in results] == [
        "appointment-account-a",
        "appointment-account-b",
        "appointment-account-a",
    ]
    assert [(identifier, config["company_id"]) for identifier, config, _ in effects] == [
        (connections[0].id, "account-a"),
        (connections[1].id, "account-b"),
    ]
    assert dispatcher.ledger.writes == 2
    connections[0].config = {"company_id": "changed-branch"}
    await db_session.flush()
    dispatcher.retarget(dispatcher.ctx)
    assert WRITE not in {tool["name"] for tool in await dispatcher.build_tools()}
    assert await dispatcher.execute_integration_tool(WRITE, WRITE_ARGS, dispatcher.generation, lambda: True) is None
    assert len(effects) == 2


@pytest.mark.parametrize("tool_name", [READ, WRITE])
@pytest.mark.parametrize("after_admission", [False, True], ids=["before-vendor", "after-vendor"])
@pytest.mark.parametrize(
    "change",
    [
        IntegrationStatusEnum.DISABLED,
        IntegrationStatusEnum.NEEDS_REAUTH,
        IntegrationStatusEnum.ERROR,
        "delete",
        "config",
        "credentials",
    ],
)
async def test_catalog_revocation_rejects_new_work_but_drains_admitted_writes(
    committed_billing_world,
    assistant_config_factory,
    integration_crypto_keys,
    monkeypatch,
    tool_name,
    after_admission,
    change,
):
    workspace_id = committed_billing_world.workspace_id
    credentials = {"user_token": "scope-a"}
    crypto = get_default_crypto()
    encrypted, version = crypto.encrypt(credentials)
    async with db_context() as db:
        connections = [
            IntegrationConnection(
                workspace_id=workspace_id,
                provider=IntegrationProviderEnum.YCLIENTS,
                display_name=f"Account {company_id}",
                external_account_id=str(company_id),
                auth_type="static_token",
                encrypted_credentials=encrypted,
                encryption_key_version=version,
                config={"company_id": company_id},
                status=IntegrationStatusEnum.ACTIVE,
            )
            for company_id in (7301, 7302)
        ]
        db.add_all(connections)
        await db.commit()
        connection_id, other_id = [connection.id for connection in connections]

    config = assistant_config_factory(
        workspace_id=workspace_id,
        enabled_integration_connection_ids=[connection_id],
        enabled_mcp_connection_ids=[],
    )
    dispatcher = ToolDispatcher(
        ToolContext(config, config.assistant_id, "committed-revocation", CallDirectionEnum.INCOMING),
        [
            MessageInput(
                speaker=SpeakerEnum.ASSISTANT,
                content="Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?",
            )
        ],
    )
    entered, release = asyncio.Event(), asyncio.Event()
    requests, effects = [], []
    writes = tool_name == WRITE
    arguments = dict(WRITE_ARGS) if writes else {"query": "стрижка"}
    new_arguments = {**arguments, "service_id": 43} if writes else {"query": "маникюр"}
    outcome = (
        IntegrationOutcome.written("Запись сохранена", "87301")
        if writes
        else IntegrationOutcome.read("Стрижка в филиале 7301")
    )

    async def execute(context, name, args):
        requests.append((context.connection_id, name, dict(args)))
        entered.set()
        await release.wait()
        effects.append(
            (
                context.workspace_id,
                context.connection_id,
                context.provider,
                dict(context.config),
                dict(context.credentials),
                context.direction,
            )
        )
        return outcome

    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    monkeypatch.setitem(registry.PROVIDERS, IntegrationProviderEnum.YCLIENTS, replace(spec, executor=execute))
    monkeypatch.setattr(dispatcher, "check_knowledge", AsyncMock(return_value=False))
    assert tool_name in {tool["name"] for tool in await dispatcher.build_tools()}
    captured = dispatcher.integration_targets[tool_name]
    assert captured.connection_id == connection_id
    assert captured.config == {"company_id": 7301}
    assert captured.credentials == credentials
    pending = None
    try:
        async with asyncio.timeout(3):
            if after_admission:
                pending = asyncio.create_task(
                    dispatcher.execute_integration_tool(tool_name, arguments, dispatcher.generation, lambda: True)
                )
                await entered.wait()
                assert requests == [(connection_id, tool_name, arguments)]
                assert dispatcher.ledger.writes == int(writes)
                assert len(dispatcher.ledger.pending) == int(writes)
                assert effects == []

            async with db_context() as db:
                connection = await db.get(IntegrationConnection, connection_id)
                assert connection.status is IntegrationStatusEnum.ACTIVE
                if isinstance(change, IntegrationStatusEnum):
                    assert set_connection_status(connection, change, "test revocation")
                elif change == "delete":
                    await db.delete(connection)
                elif change == "config":
                    connection.config = {"company_id": 7399}
                elif change == "credentials":
                    connection.encrypted_credentials, connection.encryption_key_version = crypto.encrypt(
                        {"user_token": "scope-b"}
                    )
                else:
                    raise AssertionError(change)
                await db.commit()

            async with db_context() as db:
                connection = await db.get(IntegrationConnection, connection_id)
                assert (await db.get(IntegrationConnection, other_id)).status is IntegrationStatusEnum.ACTIVE
                if isinstance(change, IntegrationStatusEnum):
                    assert connection.status is change
                elif change == "delete":
                    assert connection is None
                elif change == "config":
                    assert connection.config == {"company_id": 7399}
                elif change == "credentials":
                    assert crypto.decrypt(
                        connection.encrypted_credentials,
                        version=connection.encryption_key_version,
                    ) == {"user_token": "scope-b"}

            release.set()
            if pending is not None:
                assert await pending == outcome
            refused = await dispatcher.execute_integration_tool(
                tool_name, new_arguments if after_admission else arguments, dispatcher.generation, lambda: True
            )
            assert refused.action_blocked
            assert requests == ([(connection_id, tool_name, arguments)] if after_admission else [])
            assert effects == (
                [
                    (
                        workspace_id,
                        connection_id,
                        IntegrationProviderEnum.YCLIENTS,
                        {"company_id": 7301},
                        credentials,
                        CallDirectionEnum.INCOMING,
                    )
                ]
                if after_admission
                else []
            )
            key = write_key(tool_name, arguments, str(connection_id))
            assert set(dispatcher.ledger.replays) == ({key} if writes and after_admission else set())
            assert dispatcher.ledger.replay_of(key) == (outcome if writes and after_admission else None)
            assert dispatcher.ledger.writes == int(writes and after_admission)
            assert dispatcher.ledger.unknown_calls == 0
            assert dispatcher.ledger.pending == {}
            assert dispatcher.ledger.charged_as_write == {}
            assert dispatcher.active_tool_calls == 0
    finally:
        release.set()
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize("writes", [False, True])
@pytest.mark.parametrize("after_admission", [False, True])
async def test_mcp_catalog_configuration_changes_cannot_retarget_a_discovered_operation(
    db_session,
    test_user,
    assistant_config_factory,
    integration_crypto_keys,
    monkeypatch,
    writes,
    after_admission,
):
    encrypted, version = get_default_crypto().encrypt({"headers": {"Authorization": "Bearer scope-a"}})
    connection = McpConnection(
        workspace_id=test_user.workspace_id,
        display_name="Account A",
        server_url="https://account-a.invalid/mcp",
        transport=McpTransportEnum.STREAMABLE_HTTP,
        auth_type=McpAuthTypeEnum.BEARER,
        encrypted_credentials=encrypted,
        encryption_key_version=version,
    )
    db_session.add(connection)
    await db_session.flush()
    config = assistant_config_factory(
        workspace_id=test_user.workspace_id,
        enabled_integration_connection_ids=[],
        enabled_mcp_connection_ids=[connection.id],
    )
    dispatcher = ToolDispatcher(ToolContext(config, config.assistant_id, "mcp-binding", None), [])
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def execute(url, transport, headers, name, arguments, current, writes_external):
        calls.append((url, transport, dict(headers), name, writes_external))
        entered.set()
        await release.wait()
        return SimpleNamespace(text="Account A result", is_error=False)

    service = SimpleNamespace(
        discover_tools=AsyncMock(
            return_value=[
                {"name": "lookup", "parameters": {"type": "object"}, "annotations": {"read_only": not writes}}
            ]
        ),
        call_tool=execute,
    )
    monkeypatch.setattr(f"{DISPATCH_MODULE}.get_mcp_client_service", lambda: service)
    monkeypatch.setattr(dispatcher, "check_knowledge", AsyncMock(return_value=False))
    name = f"mcp_{connection.id.hex[:8]}_lookup"
    assert name in {tool["name"] for tool in await dispatcher.build_tools()}
    pending = None
    try:
        async with asyncio.timeout(3):
            if after_admission:
                pending = asyncio.create_task(
                    dispatcher.execute_mcp_tool(name, {}, dispatcher.generation, lambda: True)
                )
                await entered.wait()
            connection.server_url = "https://account-b.invalid/mcp"
            connection.encrypted_credentials, connection.encryption_key_version = get_default_crypto().encrypt(
                {"headers": {"Authorization": "Bearer scope-b"}}
            )
            await db_session.flush()
            release.set()
            if pending:
                assert (await pending).text == "Account A result"
            blocked = await dispatcher.execute_mcp_tool(name, {}, dispatcher.generation, lambda: True)
            assert blocked.action_blocked
            dispatcher.retarget(dispatcher.ctx)
            assert name not in {tool["name"] for tool in await dispatcher.build_tools()}
            assert calls == (
                [
                    (
                        "https://account-a.invalid/mcp",
                        McpTransportEnum.STREAMABLE_HTTP,
                        {"Authorization": "Bearer scope-a"},
                        "lookup",
                        writes,
                    )
                ]
                if after_admission
                else []
            )
            assert dispatcher.ledger.writes == int(writes and after_admission)
            service.discover_tools.assert_awaited_once()
    finally:
        release.set()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)


async def _offer_mcp(dispatcher, name, writes):
    definition = {
        "name": name,
        "writes_external": writes,
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    with (
        patch.object(dispatcher, "check_knowledge", AsyncMock(return_value=False)),
        patch.object(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[])),
        patch.object(dispatcher, "_mcp_tool_definitions", AsyncMock(return_value=[definition])),
    ):
        await dispatcher.build_tools()


async def _authority(monkeypatch):
    config = AssistantConfig(
        workspace_id=uuid4(),
        assistant_id=uuid4(),
        name="Первый",
        system_prompt="Первый",
        raw_system_prompt="Первый",
        voice="sofia",
        enabled_integration_connection_ids=[uuid4()],
        enabled_mcp_connection_ids=[uuid4()],
    )
    first = ToolContext(
        assistant_config=config,
        assistant_id=config.assistant_id,
        session_id="authority-test",
        caller_direction=None,
    )
    second_config = config.model_copy(
        update={
            "assistant_id": uuid4(),
            "name": "Второй",
            "enabled_integration_connection_ids": [uuid4()],
        }
    )
    second = replace(first, assistant_config=second_config, assistant_id=second_config.assistant_id)
    dispatcher = ToolDispatcher(
        ctx=first,
        transcript=[
            MessageInput(
                speaker=SpeakerEnum.ASSISTANT,
                content="Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?",
            )
        ],
    )
    await _offer(dispatcher, monkeypatch)
    return dispatcher, first, second


async def test_paused_tool_message_cannot_borrow_the_next_assistants_connections(monkeypatch):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    handler = make_call_handler(assistant_config=first.assistant_config)
    handler.tools_executor.dispatcher = dispatcher
    entered, release = asyncio.Event(), asyncio.Event()
    messages = []
    contacted = []

    async def persist(message):
        messages.append(message)
        if len(messages) == 1:
            entered.set()
            await release.wait()

    async def vendor(**kwargs):
        contacted.append([kwargs["context"].connection_id])
        return IntegrationOutcome.read("Доступная услуга")

    handler.update_call_messages = persist
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    async with asyncio.timeout(2):
        await handler.tool_runner.spawn({"name": READ, "arguments": {}, "call_id": "old"}, dispatcher.generation)
        await entered.wait()
        dispatcher.retarget(second)
        release.set()
        await handler.tool_runner.drain()
        assert contacted == []
        assert not handler.provider_ws.send.called

        await _offer(dispatcher, monkeypatch)
        await handler.tool_runner.spawn({"name": READ, "arguments": {}, "call_id": "new"}, dispatcher.generation)
        await handler.tool_runner.drain()
    assert contacted == [second.assistant_config.enabled_integration_connection_ids]
    assert handler.provider_ws.send.called


@pytest.mark.parametrize("tool_name", [READ, WRITE])
@pytest.mark.parametrize("invalidate", ["generation", "caller"])
async def test_authority_lost_during_integration_refresh_never_admits_the_old_request(
    monkeypatch,
    tool_name,
    invalidate,
):
    dispatcher, _, second = await _authority(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    current = True

    async def refresh(context, is_current):
        assert is_current()
        entered.set()
        await release.wait()
        assert not is_current()
        return context

    vendor = AsyncMock(return_value=IntegrationOutcome.written("Запись сохранена", "87301"))
    monkeypatch.setattr(f"{DISPATCH_MODULE}.refresh_integration_context", refresh)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    async with asyncio.timeout(2):
        task = asyncio.create_task(
            dispatcher.execute_integration_tool(
                tool_name,
                WRITE_ARGS if tool_name == WRITE else {},
                dispatcher.generation,
                lambda: current,
            )
        )
        try:
            await entered.wait()
            assert dispatcher.ledger.writes == 0
            assert dispatcher.ledger.pending == {}
            assert dispatcher.ledger.replays == {}
            assert dispatcher.ledger.charged_as_write == {}
            assert dispatcher.active_tool_calls == 0
            if invalidate == "generation":
                dispatcher.retarget(second)
            else:
                current = False
            release.set()
            assert await task is None
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
    vendor.assert_not_awaited()
    assert dispatcher.ledger.writes == 0
    assert dispatcher.ledger.pending == {}
    assert dispatcher.ledger.replays == {}
    assert dispatcher.active_tool_calls == 0


@pytest.mark.parametrize("tool_name", [READ, WRITE])
async def test_retarget_during_mcp_lookup_never_admits_the_old_request(monkeypatch, tool_name):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    connection_id = first.assistant_config.enabled_mcp_connection_ids[0]
    name = f"mcp_{connection_id.hex[:8]}_{tool_name}"
    await _offer_mcp(dispatcher, name, tool_name == WRITE)
    connection = SimpleNamespace(id=connection_id, server_url="https://fake.invalid", transport="http")
    entered, release = asyncio.Event(), asyncio.Event()

    async def lookup(config):
        entered.set()
        await release.wait()
        return [connection]

    vendor = AsyncMock(return_value=SimpleNamespace(text="Выполнено", is_error=False))
    monkeypatch.setattr(dispatcher, "_load_mcp_connections", lookup)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.connection_auth_headers", lambda *args: {})
    monkeypatch.setattr(f"{DISPATCH_MODULE}.get_default_crypto", lambda: None)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.get_mcp_client_service", lambda: SimpleNamespace(call_tool=vendor))
    async with asyncio.timeout(2):
        task = asyncio.create_task(dispatcher.execute_mcp_tool(name, {}, dispatcher.generation, lambda: True))
        await entered.wait()
        dispatcher.retarget(second)
        release.set()
        assert await task is None
    vendor.assert_not_awaited()
    assert dispatcher.ledger.writes == 0
    assert dispatcher.ledger.pending == {}


@pytest.mark.parametrize("tool_name", [READ, WRITE])
@pytest.mark.parametrize("same_account", [False, True])
async def test_already_dispatched_work_finishes_under_original_authority_without_steering_new_session(
    monkeypatch,
    tool_name,
    same_account,
):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    if same_account:
        second = replace(
            second,
            assistant_config=second.assistant_config.model_copy(
                update={
                    "enabled_integration_connection_ids": first.assistant_config.enabled_integration_connection_ids,
                }
            ),
        )
    handler = make_call_handler(assistant_config=first.assistant_config)
    handler.tools_executor.dispatcher = dispatcher
    recorded = []
    handler.update_call_messages = AsyncMock(side_effect=recorded.append)
    entered, release = asyncio.Event(), asyncio.Event()
    contacted = []

    async def vendor(**kwargs):
        contacted.append([kwargs["context"].connection_id])
        entered.set()
        await release.wait()
        return (
            IntegrationOutcome.written("Запись сохранена", "7")
            if tool_name == WRITE
            else IntegrationOutcome.read("Запись сохранена")
        )

    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    try:
        async with asyncio.timeout(2):
            await handler.tool_runner.spawn(
                {"name": tool_name, "arguments": WRITE_ARGS if tool_name == WRITE else {}, "call_id": "old"},
                0,
            )
            await entered.wait()
            dispatcher.retarget(second)
            drain = asyncio.create_task(handler.tool_runner.drain())
            await asyncio.sleep(0)
            assert not drain.done()
            release.set()
            await drain
    finally:
        release.set()
        await handler.tool_runner.drain()
        await handler._cp_drain_costs()
    assert contacted == [first.assistant_config.enabled_integration_connection_ids]
    assert any("Запись сохранена" in message.content for message in recorded)
    assert not handler.provider_ws.send.called
    assert dispatcher.ledger.pending == {}
    if tool_name == WRITE:
        expected = IntegrationOutcome.written("Запись сохранена", "7")
        assert (
            dispatcher.ledger.replay_of(
                write_key(WRITE, WRITE_ARGS, str(first.assistant_config.enabled_integration_connection_ids[0]))
            )
            == expected
        )
        await _offer(dispatcher, monkeypatch)
        replay = await dispatcher.execute_integration_tool(WRITE, WRITE_ARGS, dispatcher.generation, lambda: True)
        assert replay == expected
        assert len(contacted) == (1 if same_account else 2)
        assert contacted[-1] == second.assistant_config.enabled_integration_connection_ids


async def test_retarget_clears_read_and_knowledge_state_but_keeps_the_call_ledger(monkeypatch):
    authority = await _authority(monkeypatch)
    dispatcher, _, second = authority
    dispatcher.has_knowledge = dispatcher.knowledge_checked = True
    dispatcher.vector_store_id = "old-store"
    ledger = dispatcher.ledger
    dispatcher.retarget(second)
    assert dispatcher.integration_targets == {}
    assert dispatcher.vector_store_id is None
    assert not dispatcher.has_knowledge and not dispatcher.knowledge_checked
    assert dispatcher.ledger is ledger


@pytest.mark.parametrize("source", ["integration", "mcp"])
async def test_explicit_stale_generation_is_refused_before_lookup(monkeypatch, source):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    generation = dispatcher.generation
    dispatcher.retarget(second)
    vendor = AsyncMock(return_value=IntegrationOutcome.read("Не должно исполниться"))
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    monkeypatch.setattr(dispatcher, "_load_mcp_connections", lookup)
    name = (
        READ if source == "integration" else f"mcp_{first.assistant_config.enabled_mcp_connection_ids[0].hex[:8]}_read"
    )
    if source == "integration":
        await _offer(dispatcher, monkeypatch)
    else:
        await _offer_mcp(dispatcher, name, False)
    assert name in dispatcher.offered_tools
    execute = dispatcher.execute_integration_tool if source == "integration" else dispatcher.execute_mcp_tool
    assert await execute(name, {}, generation=generation, is_current=lambda: True) is None
    vendor.assert_not_awaited()
    lookup.assert_not_awaited()


async def test_a_duplicate_waiting_for_an_admitted_write_does_not_become_new_work_after_retarget(monkeypatch):
    authority = await _authority(monkeypatch)
    dispatcher, _, second = authority
    entered, release, joined = asyncio.Event(), asyncio.Event(), asyncio.Event()
    contacted = []

    async def vendor(**kwargs):
        contacted.append(kwargs)
        entered.set()
        await release.wait()
        return IntegrationOutcome.written("Запись создана")

    async def duplicate():
        joined.set()
        return await dispatcher.execute_integration_tool(WRITE, WRITE_ARGS, dispatcher.generation, lambda: True)

    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    async with asyncio.timeout(2):
        original = asyncio.create_task(
            dispatcher.execute_integration_tool(WRITE, WRITE_ARGS, dispatcher.generation, lambda: True)
        )
        await entered.wait()
        duplicate_task = asyncio.create_task(duplicate())
        await joined.wait()
        assert dispatcher.ledger.writes == 1
        dispatcher.retarget(second)
        release.set()
        assert (await original).wrote
        assert await duplicate_task is None
    assert len(contacted) == 1
    assert dispatcher.ledger.writes == 1
    assert dispatcher.ledger.pending == {}


async def test_old_mcp_build_cannot_repopulate_new_read_permissions(monkeypatch):
    authority = await _authority(monkeypatch)
    dispatcher, _, second = authority
    entered, release = asyncio.Event(), asyncio.Event()

    async def discover():
        entered.set()
        await release.wait()
        return [
            {
                "name": "mcp_old_read",
                "writes_external": False,
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            }
        ]

    monkeypatch.setattr(dispatcher, "check_knowledge", AsyncMock(return_value=False))
    monkeypatch.setattr(dispatcher, "_integration_tool_definitions", AsyncMock(return_value=[]))
    monkeypatch.setattr(dispatcher, "_mcp_tool_definitions", discover)
    async with asyncio.timeout(2):
        old_build = asyncio.create_task(dispatcher.build_tools())
        await entered.wait()
        dispatcher.retarget(second)
        monkeypatch.setattr(
            dispatcher,
            "_mcp_tool_definitions",
            AsyncMock(
                return_value=[
                    {
                        "name": "mcp_new_read",
                        "writes_external": False,
                        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
                    }
                ]
            ),
        )
        await dispatcher.build_tools()
        release.set()
        assert await old_build == []
    assert list(dispatcher.offered_tools) == ["mcp_new_read"]


@pytest.mark.parametrize("old_fails", [False, True])
async def test_old_knowledge_lookup_cannot_replace_the_new_store(monkeypatch, old_fails):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    entered, release = asyncio.Event(), asyncio.Event()

    async def store(assistant_id):
        if assistant_id == first.assistant_id:
            entered.set()
            await release.wait()
            if old_fails:
                raise RuntimeError("old lookup failed late")
            return "old-store"
        return "new-store"

    db_context = AsyncMock()
    service = SimpleNamespace(assistant_has_documents=AsyncMock(return_value=True), get_assistant_vector_store_id=store)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.db_context", lambda: db_context)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.KnowledgeService", lambda db: service)
    async with asyncio.timeout(2):
        old_lookup = asyncio.create_task(dispatcher.check_knowledge())
        await entered.wait()
        dispatcher.retarget(second)
        assert await dispatcher.check_knowledge()
        release.set()
        assert not await old_lookup
    assert dispatcher.has_knowledge and dispatcher.knowledge_checked
    assert dispatcher.vector_store_id == "new-store"


@pytest.mark.parametrize("pause_at", ["vendor", "browser"])
async def test_web_late_result_does_not_steer_the_new_session(monkeypatch, pause_at):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    handler = make_web_handler(assistant_config=first.assistant_config)
    handler.dispatcher = dispatcher
    entered, release = asyncio.Event(), asyncio.Event()
    contacted = []

    async def vendor(**kwargs):
        contacted.append([kwargs["context"].connection_id])
        if pause_at == "vendor":
            entered.set()
            await release.wait()
        return IntegrationOutcome.read("Доступная услуга")

    async def browser(message):
        if pause_at == "browser":
            entered.set()
            await release.wait()

    handler.send_to_browser = browser
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    async with asyncio.timeout(2):
        await handler.tool_runner.spawn({"name": READ, "arguments": {}, "call_id": "old"}, 0)
        await entered.wait()
        dispatcher.retarget(second)
        release.set()
        await handler.tool_runner.drain()
    assert contacted == [first.assistant_config.enabled_integration_connection_ids]
    assert not handler.provider_ws.send.called


@pytest.mark.parametrize("make_handler", [make_call_handler, make_web_handler], ids=["telephony", "web"])
async def test_retarget_between_tool_output_and_response_create_does_not_start_a_new_reply(monkeypatch, make_handler):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    handler = make_handler(assistant_config=first.assistant_config)
    if make_handler is make_call_handler:
        handler.tools_executor.dispatcher = dispatcher
        handler.update_call_messages = AsyncMock()
    else:
        handler.dispatcher = dispatcher
    entered, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def send(raw):
        frame = provider_event(raw)
        sent.append(frame)
        if frame["type"] == "conversation.item.create":
            entered.set()
            await release.wait()

    handler.provider_ws.send = send
    vendor = AsyncMock(return_value=IntegrationOutcome.read("Доступная услуга"))
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    async with asyncio.timeout(2):
        await handler.tool_runner.spawn({"name": READ, "arguments": {}, "call_id": "old"}, 0)
        await entered.wait()
        dispatcher.retarget(second)
        release.set()
        await handler.tool_runner.drain()
    vendor.assert_awaited_once()
    assert [frame["type"] for frame in sent] == ["conversation.item.create"]


@pytest.mark.parametrize("make_handler", [make_call_handler, make_web_handler], ids=["telephony", "web"])
@pytest.mark.parametrize("new_created_first", [False, True], ids=["old-done-first", "new-created-first"])
async def test_response_started_before_retarget_cannot_finish_with_new_tool_authority(
    monkeypatch,
    make_handler,
    new_created_first,
):
    authority = await _authority(monkeypatch)
    dispatcher, first, second = authority
    handler = make_handler(assistant_config=first.assistant_config)
    if make_handler is make_call_handler:
        handler.tools_executor.dispatcher = dispatcher
        handler.event_dispatcher.register("response.done", handler.handle_response_done)
        handler.update_call_messages = AsyncMock()
    else:
        handler.dispatcher = dispatcher
    handler._cp_record_response_usage = AsyncMock()
    handler._cp_spawn_control_tail = Mock()
    handler._cp_synthesize_line = AsyncMock(return_value=SynthesizedSpeech(b"\x00\x00" * 240, ()))
    contacted = []

    async def vendor(**kwargs):
        contacted.append([kwargs["context"].connection_id])
        return IntegrationOutcome.read("Доступная услуга")

    async def created(response_id):
        await handler._cp_dispatch_provider_event(orjson.dumps(native_response_created(handler, response_id)).decode())

    async def done(response_id):
        await handler._cp_dispatch_provider_event(
            orjson.dumps(
                {
                    "type": "response.done",
                    "response": {
                        "id": response_id,
                        "status": "completed",
                        "output": [{"type": "function_call", "name": READ, "arguments": "{}", "call_id": response_id}],
                    },
                }
            ).decode()
        )
        await handler.tool_runner.drain()

    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    async with asyncio.timeout(2):
        await created("old-response")
        dispatcher.retarget(second)
        handler.assistant_config = second.assistant_config
        tools = await _offer(dispatcher, monkeypatch)
        monkeypatch.setattr(dispatcher, "build_tools", AsyncMock(return_value=tools))
        await handler._cp_push_active_config()
        if new_created_first:
            await created("new-response")
        await done("old-response")
        assert contacted == []
        if not new_created_first:
            await created("new-response")
        await done("new-response")
        assert contacted == [second.assistant_config.enabled_integration_connection_ids]
        await done("unknown-response")
        assert len(contacted) == 1


async def _native_authority_leg(make_leg, lifecycle_leg, monkeypatch):
    leg = await lifecycle_leg(make_leg)
    h = leg.h
    del h._cp_spawn_tool_call
    h._launch_control_decision = Mock()
    h.assistant_config = h.assistant_config.model_copy(
        update={
            "enabled_integration_connection_ids": [uuid4()],
            "enabled_mcp_connection_ids": [],
        }
    )
    dispatcher = leg.dispatcher
    dispatcher.ctx = replace(dispatcher.ctx, assistant_config=h.assistant_config)
    spec = registry.get(IntegrationProviderEnum.YCLIENTS)
    offered = await offer_integrations(dispatcher, [tool for tool in spec.tools if tool.name == WRITE], monkeypatch)
    classification = classify_tools(offered)
    if leg.name == "web":
        h.tools = classification
    else:
        h.tools_executor.tools = classification
    assert WRITE in dispatcher.offered_tools and classification.writes == frozenset({WRITE})
    response_id = f"resp_{uuid4().hex}"
    await _native_created(leg, response_id)
    await _lifecycle_event(leg, _lifecycle_audio(response_id))
    readback = "Записываю: телефон 999 123 45 67, первое мая в 11:00. Верно?"
    await _lifecycle_event(leg, _lifecycle_done(response_id, readback))
    assert any(message.content == readback for message in h.state.messages)
    h.clock.advance(2)
    h.provider_ws.send.reset_mock()
    return leg


async def _native_created(leg, response_id):
    await _lifecycle_event(leg, {"type": "response.created", "response": {"id": response_id}})


async def _native_caller(leg, transcript):
    h = leg.h
    await h._cp_leg_speech_started()
    await h._cp_leg_speech_stopped()
    await _lifecycle_event(
        leg,
        {"type": "conversation.item.input_audio_transcription.completed", "transcript": transcript},
    )


async def _native_write_done(leg, response_id, call_id):
    await _lifecycle_event(
        leg,
        {
            "type": "response.done",
            "response": {
                "id": response_id,
                "status": "completed",
                "output": [
                    {
                        "type": "function_call",
                        "id": f"fc_{uuid4().hex}",
                        "name": WRITE,
                        "arguments": orjson.dumps(WRITE_ARGS).decode(),
                        "call_id": call_id,
                    }
                ],
            },
        },
    )


def _native_wire(leg):
    return [provider_event(call.args[0]) for call in leg.h.provider_ws.send.call_args_list]


def _assert_native_result(leg, call_id, outcome):
    assert _native_wire(leg)[-2:] == [
        {
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": fence_tool_result(orjson.dumps({"status": outcome.status, "result": outcome.text}).decode()),
            },
        },
        {"type": "response.create"},
    ]


async def _native_stored_messages(leg):
    if leg.name == "telephony":
        async with db_context() as db:
            return list(
                await db.execute(
                    select(Message.kind, Message.content, Message.action_outcome)
                    .where(Message.call_id == leg.h.call.id)
                    .order_by(Message.sequence)
                )
            )
    return [
        (
            message.kind,
            message.content,
            message.action_outcome.model_dump(mode="json") if message.action_outcome else None,
        )
        for message in leg.h.state.messages
    ]


@pytest.mark.usefixtures("fresh_session_db")
@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("pause_at", ["request", "vendor"])
@pytest.mark.parametrize("onset_first", [False, True], ids=["completion-first", "onset-first"])
async def test_native_write_caller_onset_respects_admission_boundary(
    make_leg,
    lifecycle_leg,
    monkeypatch,
    pause_at,
    onset_first,
):
    leg = await _native_authority_leg(make_leg, lifecycle_leg, monkeypatch)
    h, dispatcher = leg.h, leg.dispatcher
    entered, release = asyncio.Event(), asyncio.Event()
    outcome = IntegrationOutcome.written("Запись сохранена", "appointment-73")
    context = dispatcher.ctx
    requests = []
    persist = h._cp_record_tool_message

    async def paused_persist(message):
        if pause_at == "request" and message.speaker is SpeakerEnum.TOOL_CALL and not entered.is_set():
            entered.set()
            await release.wait()
        await persist(message)

    async def vendor(**kwargs):
        requests.append(kwargs)
        if pause_at == "vendor":
            entered.set()
            await release.wait()
        return outcome

    monkeypatch.setattr(h, "_cp_record_tool_message", paused_persist)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    old_response, new_response = f"resp_{uuid4().hex}", f"resp_{uuid4().hex}"
    old_call, new_call = f"call_{uuid4().hex}", f"call_{uuid4().hex}"
    try:
        async with asyncio.timeout(3):
            await _native_caller(leg, "Да, подтверждаю запись на это время.")
            await _native_created(leg, old_response)
            await _native_write_done(leg, old_response, old_call)
            await entered.wait()
            assert len(requests) == int(pause_at == "vendor")
            if not onset_first:
                release.set()
                await h.tool_runner.drain()
                _assert_native_result(leg, old_call, outcome)
            await h._cp_leg_speech_started()
            before_release = _native_wire(leg)
            release.set()
            await h.tool_runner.drain()
            assert _native_wire(leg) == before_release
            admitted = pause_at == "vendor" or not onset_first
            assert len(requests) == int(admitted)
            rows = await _native_stored_messages(leg)
            assert any(content.startswith(WRITE) for _, content, _ in rows)
            actions = [action for kind, _, action in rows if kind is MessageKindEnum.ACTION]
            expected_action = MessageBuilder.tool_action_message(
                WRITE,
                outcome,
                None,
                context.assistant_id,
                context.assistant_config.name,
            ).action_outcome.model_dump(mode="json")
            assert actions == ([expected_action] if admitted else [])
            assert any(outcome.text in content for _, content, _ in rows) == admitted
            if admitted:
                assert (
                    dispatcher.ledger.replay_of(
                        write_key(WRITE, requests[0]["arguments"], str(requests[0]["context"].connection_id))
                    )
                    == outcome
                )
            else:
                assert dispatcher.ledger.replays == {}
            await h._cp_leg_speech_stopped()
            await _native_created(leg, new_response)
            await _lifecycle_event(
                leg,
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "Теперь снова прошу записать меня на то же время.",
                },
            )
            await _native_write_done(leg, new_response, new_call)
            await h.tool_runner.drain()
            _assert_native_result(leg, new_call, outcome)
            assert len(requests) == 1
            assert [requests[0]["context"].connection_id] == context.assistant_config.enabled_integration_connection_ids
            assert (
                dispatcher.ledger.replay_of(
                    write_key(WRITE, requests[0]["arguments"], str(requests[0]["context"].connection_id))
                )
                == outcome
            )
            assert dispatcher.ledger.writes == 1
            assert dispatcher.ledger.pending == {}
    finally:
        release.set()
        await h.tool_runner.drain()
        await h._cp_drain_costs()


@pytest.mark.usefixtures("fresh_session_db")
@pytest.mark.parametrize("make_leg", TEAM_LEGS, ids=TEAM_LEG_IDS)
@pytest.mark.parametrize("asr_first", [False, True], ids=["created-before-asr", "asr-before-created"])
async def test_native_tool_response_keeps_same_utterance_authority_when_asr_is_delayed(
    make_leg,
    lifecycle_leg,
    monkeypatch,
    asr_first,
):
    leg = await _native_authority_leg(make_leg, lifecycle_leg, monkeypatch)
    outcome = IntegrationOutcome.written("Запись сохранена", "appointment-73")
    h = leg.h
    vendor = AsyncMock(return_value=outcome)
    monkeypatch.setattr(f"{DISPATCH_MODULE}.dispatch_integration_tool", vendor)
    response_id, call_id = f"resp_{uuid4().hex}", f"call_{uuid4().hex}"
    await h._cp_leg_speech_started()
    await h._cp_leg_speech_stopped()
    if not asr_first:
        await _native_created(leg, response_id)
    await _lifecycle_event(
        leg,
        {"type": "conversation.item.input_audio_transcription.completed", "transcript": "Да, подтверждаю запись."},
    )
    if asr_first:
        await _native_created(leg, response_id)
    try:
        async with asyncio.timeout(3):
            await _native_write_done(leg, response_id, call_id)
            await leg.h.tool_runner.drain()
            vendor.assert_awaited_once()
            _assert_native_result(leg, call_id, outcome)
            rows = await _native_stored_messages(leg)
            assert any(content == "Да, подтверждаю запись." for _, content, _ in rows)
            assert any(
                kind is MessageKindEnum.ACTION and action["outcome"] == outcome.status for kind, _, action in rows
            )
            dispatched_args = vendor.await_args.kwargs["arguments"]
            assert (
                leg.dispatcher.ledger.replay_of(
                    write_key(WRITE, dispatched_args, str(vendor.await_args.kwargs["context"].connection_id))
                )
                == outcome
            )
    finally:
        await leg.h.tool_runner.drain()
        await leg.h._cp_drain_costs()
