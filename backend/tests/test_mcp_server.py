from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ToolAnnotations

from src.ai.prompt_assembler import CALL_CONTEXT_VARIABLE
from src.enums.assistant import AgentRoleEnum
from src.enums.common import WorkspaceRoleEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    PhoneNumberSourceEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    SpeakerEnum,
)
from src.infrastructure.redis import redis_context
from src.mcp_server import (
    McpPrincipal,
    _presented_api_key,
    _principal_ctx,
    build_mcp_app,
    cancel_call,
    get_call,
    list_assistants,
    list_calls,
    list_phone_numbers,
    make_call,
    search_calls,
    telephony_mcp,
    workspace_tool,
)
from src.models.call import Call
from src.security.auth import resolve_workspace_from_api_key
from src.services.api_key import APIKeyService
from src.services.dial import NoPhoneNumber
from src.services.do_not_call import OPT_OUT_REASON_CALLER_REQUEST, record_do_not_call
from src.utils.time_utils import utcnow


@pytest.mark.parametrize(
    ("tool", "field", "values"),
    [
        ("list_calls", "status", CallStatusEnum),
        ("list_calls", "direction", CallDirectionEnum),
        ("get_call", "status", CallStatusEnum),
        ("get_call", "outcome", CallOutcomeEnum),
        ("get_call", "sentiment", SentimentEnum),
        ("list_phone_numbers", "status", PhoneNumberStatusEnum),
        ("list_assistants", "role", AgentRoleEnum),
    ],
)
async def test_every_status_an_agent_can_receive_is_named_in_the_tool_schema(tool, field, values):
    listed = {t.name: t for t in await telephony_mcp.list_tools()}
    schema = listed[tool].output_schema

    def resolve(node):
        return schema["$defs"][node["$ref"].rsplit("/", 1)[-1]] if "$ref" in node else node

    def find(node):
        node = resolve(node)
        properties = node.get("properties", {})
        if field in properties:
            return properties[field]
        for child in [*properties.values(), node.get("items", {}), *node.get("anyOf", [])]:
            found = find(child) if child else None
            if found is not None:
                return found
        return None

    def enum_of(node):
        node = resolve(node)
        if "enum" in node:
            return set(node["enum"])
        return set().union(*(enum_of(option) for option in node.get("anyOf", [])))

    assert enum_of(find(schema)) == {value.value for value in values}


def test_the_key_is_read_from_a_bearer_token_or_the_x_api_key_header():
    assert _presented_api_key({"authorization": "Bearer k2"}) == "k2"
    assert _presented_api_key({"authorization": "bearer k3"}) == "k3"
    assert _presented_api_key({"x-api-key": " k1 "}) == "k1"
    assert _presented_api_key({"authorization": "Bearer k2", "x-api-key": "k1"}) == "k2"
    assert _presented_api_key({"authorization": "Basic abc"}) is None
    assert _presented_api_key({"x-api-key": " "}) is None
    assert _presented_api_key({}) is None


async def test_unauthenticated_request_is_rejected_401():
    app = build_mcp_app()
    sent = []

    async def send(msg):
        sent.append(msg)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    await app({"type": "http", "method": "POST", "path": "/", "headers": []}, receive, send)
    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 401
    assert dict(sent[0]["headers"]).get(b"www-authenticate") == b'Bearer realm="alloya"'


async def test_list_calls_is_workspace_scoped(create_call, create_test_user, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    mine = await create_call(called_number="+79990000001")
    foreign = await create_call(owner=await create_test_user(), called_number="+79990000002")

    out = await list_calls(limit=50)
    ids = {c.id for c in out}
    assert str(mine.id) in ids
    assert str(foreign.id) not in ids


async def test_list_assistants_is_workspace_scoped(create_assistant, create_test_user, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    mine = await create_assistant()
    foreign = await create_assistant(owner=await create_test_user())

    out = await list_assistants()
    ids = {a.id for a in out}
    assert str(mine.id) in ids
    assert str(foreign.id) not in ids
    got = next(a for a in out if a.id == str(mine.id))
    assert got.name == mine.name
    assert got.role == mine.role_type.value


async def test_get_call_returns_detail_for_own_call(create_call, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    call = await create_call()
    detail = await get_call(str(call.id))
    assert detail is not None
    assert detail.id == str(call.id)
    assert detail.called_number == call.called_number


async def test_get_call_returns_none_for_foreign_call(create_call, create_test_user, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    foreign = await create_call(owner=await create_test_user())
    assert await get_call(str(foreign.id)) is None


async def test_get_call_foreign_with_transcript_is_none(create_call, create_test_user, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    foreign = await create_call(owner=await create_test_user())
    assert await get_call(str(foreign.id), include_transcript=True) is None


async def test_get_call_includes_ordered_transcript_on_request(create_call, create_message, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    call = await create_call()
    await create_message(call.id, speaker=SpeakerEnum.ASSISTANT, content="Здравствуйте!", sequence=0)
    await create_message(call.id, speaker=SpeakerEnum.SYSTEM, content="служебное сообщение", sequence=1)
    await create_message(call.id, speaker=SpeakerEnum.CALLER, content="Хочу записаться.", sequence=2)
    detail = await get_call(str(call.id), include_transcript=True)
    assert [(t.speaker, t.text) for t in detail.transcript] == [
        ("assistant", "Здравствуйте!"),
        ("caller", "Хочу записаться."),
    ]
    assert (await get_call(str(call.id))).transcript is None


async def test_tool_requires_workspace_context():
    _principal_ctx.set(None)
    with pytest.raises(PermissionError):
        await list_calls()


async def test_get_call_includes_recording_when_requested(create_call, test_call, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    with_rec = await get_call(str(test_call.id), include_recording=True)
    assert with_rec.recording_url is not None
    assert (await get_call(str(test_call.id))).recording_url is None
    no_rec = await get_call(str((await create_call()).id), include_recording=True)
    assert no_rec.recording_url is None


async def test_make_call_queues_and_persists(test_assistant, create_phone_number, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        result = await make_call(called_number="+79991234567", assistant_id=str(test_assistant.id))

    assert result.status == "queued"
    mock_task.kiq.assert_awaited_once_with(result.call_id)
    detail = await get_call(result.call_id)
    assert detail is not None
    assert detail.direction == "outgoing"
    assert detail.status == "queued"


async def test_make_call_context_reaches_the_assistant_briefing(
    test_assistant,
    create_phone_number,
    test_user,
    db_session,
):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        result = await make_call(
            called_number="+79991234567",
            assistant_id=str(test_assistant.id),
            context="Заказ №123 готов, доставка в пятницу — сообщить клиенту.",
        )

    call = await db_session.get(Call, UUID(result.call_id))
    assert call.call_variables == {CALL_CONTEXT_VARIABLE: "Заказ №123 готов, доставка в пятницу — сообщить клиенту."}


async def test_cancel_call_stops_a_scheduled_call_and_replays_idempotently(create_call, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    call = await create_call(status=CallStatusEnum.SCHEDULED, scheduled_at=utcnow() + timedelta(hours=3))

    first = await cancel_call(str(call.id))
    again = await cancel_call(str(call.id))

    assert first.status == "cancelled"
    assert again.status == "cancelled"
    assert "already" in again.message


async def test_cancel_call_refuses_a_finished_call(create_call, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    call = await create_call(status=CallStatusEnum.COMPLETED)

    with pytest.raises(ValueError, match="completed"):
        await cancel_call(str(call.id))


async def test_cancel_call_never_touches_a_foreign_workspace(create_call, create_test_user, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    foreign = await create_call(owner=await create_test_user(), status=CallStatusEnum.SCHEDULED)

    with pytest.raises(ValueError, match="not found"):
        await cancel_call(str(foreign.id))


async def test_cancel_call_is_write_gated(create_call, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.VIEWER,
            email_verified=True,
        )
    )
    call = await create_call(status=CallStatusEnum.SCHEDULED)

    with pytest.raises(PermissionError):
        await cancel_call(str(call.id))


async def test_search_calls_finds_a_conversation_by_its_words(create_call, create_message, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    hit = await create_call(called_number="+79990001111")
    await create_message(hit.id, speaker=SpeakerEnum.CALLER, content="жалуюсь на доставку заказа", sequence=0)
    other = await create_call(called_number="+79990002222")
    await create_message(other.id, speaker=SpeakerEnum.CALLER, content="хочу записаться на стрижку", sequence=0)

    out = await search_calls("доставка заказа")

    ids = [c.id for c in out]
    assert str(hit.id) in ids
    assert str(other.id) not in ids


async def test_list_calls_since_filters_out_older_calls(create_call, test_user, db_session):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    old = await create_call(called_number="+79990003333")
    fresh = await create_call(called_number="+79990004444")
    cutoff = utcnow() - timedelta(hours=1)
    await db_session.execute(
        Call.__table__.update().where(Call.id == old.id).values(created_at=cutoff - timedelta(days=2))
    )
    await db_session.commit()

    out = await list_calls(limit=50, since=cutoff)

    ids = [c.id for c in out]
    assert str(fresh.id) in ids
    assert str(old.id) not in ids


async def test_list_phone_numbers_scopes_and_flags_dialability(create_phone_number, create_test_user, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    mine = await create_phone_number(phone_number="+79001110001")
    forwarding = await create_phone_number(phone_number="+79001110002", source=PhoneNumberSourceEnum.BYOC_FORWARDING)
    foreign = await create_phone_number(owner=await create_test_user(), phone_number="+79001110003")

    out = await list_phone_numbers()

    by_id = {n.id: n for n in out}
    assert str(mine.id) in by_id
    assert by_id[str(mine.id)].can_place_calls is True
    assert by_id[str(forwarding.id)].can_place_calls is False
    assert str(foreign.id) not in by_id


async def test_make_call_dials_from_the_chosen_number(test_assistant, create_phone_number, test_user, db_session):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number(phone_number="+79001110001")
    second = await create_phone_number(phone_number="+79001110002")
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        result = await make_call(
            called_number="+79991234567",
            assistant_id=str(test_assistant.id),
            phone_number_id=str(second.id),
        )

    call = await db_session.get(Call, UUID(result.call_id))
    assert call.outgoing_number == second.phone_number


async def test_make_call_names_the_bad_phone_number_id(test_assistant, create_phone_number, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number(phone_number="+79001110001")

    with pytest.raises(ValueError, match="list_phone_numbers"):
        await make_call(called_number="+79991234567", assistant_id=str(test_assistant.id), phone_number_id=str(uuid4()))


async def test_make_call_blocks_foreign_destination(test_assistant, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        with pytest.raises(ValueError, match="only allowed"):
            await make_call(called_number="+12025551234", assistant_id=str(test_assistant.id))
    mock_task.kiq.assert_not_awaited()


async def test_make_call_names_a_number_that_asked_not_to_be_called(
    test_assistant,
    create_phone_number,
    test_user,
    db_session,
):
    await create_phone_number(source=PhoneNumberSourceEnum.PROVIDER_RENTED)
    await record_do_not_call(db_session, test_user.workspace_id, "+79161234567", None, OPT_OUT_REASON_CALLER_REQUEST)
    await db_session.commit()
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        with pytest.raises(ValueError, match="asked not to be called"):
            await make_call(called_number="+79161234567", assistant_id=test_assistant.id)
    mock_task.kiq.assert_not_awaited()


async def test_make_call_blocks_premium_destination(test_assistant, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    with pytest.raises(ValueError, match="not supported"):
        await make_call(called_number="+78031234567", assistant_id=str(test_assistant.id))


async def test_make_call_rejects_foreign_assistant(create_assistant, create_test_user, create_phone_number, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    foreign = await create_assistant(owner=await create_test_user())
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        with pytest.raises(ValueError, match="not found"):
            await make_call(called_number="+79991234567", assistant_id=str(foreign.id))
    mock_task.kiq.assert_not_awaited()


async def test_make_call_requires_a_phone_number(test_assistant, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        with pytest.raises(ValueError, match="No connected phone"):
            await make_call(called_number="+79991234567", assistant_id=str(test_assistant.id))
    mock_task.kiq.assert_not_awaited()


async def test_make_call_blocked_when_billing_disallows(test_assistant, create_phone_number, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with (
        patch("src.services.dial.can_workspace_make_calls", AsyncMock(return_value=(False, "no balance"))),
        patch("src.services.dial.process_call_task") as mock_task,
    ):
        mock_task.kiq = AsyncMock()
        with pytest.raises(ValueError, match="cannot place calls right now") as exc_info:
            await make_call(called_number="+79991234567", assistant_id=str(test_assistant.id))
        assert "no balance" not in str(exc_info.value)
    mock_task.kiq.assert_not_awaited()


async def test_make_call_schedules_for_future(test_user, test_assistant, create_phone_number):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as task:
        task.kiq = AsyncMock()
        placed = await make_call(
            called_number="+79991234567",
            assistant_id=str(test_assistant.id),
            scheduled_at=utcnow() + timedelta(days=1),
        )
    assert placed.status == "scheduled"
    task.kiq.assert_not_awaited()


async def test_make_call_rejects_past_schedule(test_user, test_assistant, create_phone_number):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with pytest.raises(ValueError, match="future"):
        await make_call(
            called_number="+79991234567",
            assistant_id=str(test_assistant.id),
            scheduled_at=utcnow() - timedelta(hours=1),
        )


EXPECTED_TOOLS = {
    "get_call",
    "make_call",
    "cancel_call",
    "list_calls",
    "search_calls",
    "list_assistants",
    "list_phone_numbers",
}


def _http_client(app, headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://localhost",
        headers=headers,
        follow_redirects=True,
        timeout=httpx2.Timeout(30.0),
    )


async def _api_key(db_session, test_user) -> str:
    async with redis_context() as redis:
        _, plain = await APIKeyService(db_session, redis).create_api_key(
            test_user.workspace_id,
            "e2e",
            test_user.user.id,
        )
    return plain


async def test_mcp_protocol_end_to_end(db_session, test_user, test_assistant, create_phone_number):
    app = FastAPI()
    app.mount("/mcp", build_mcp_app())
    key = await _api_key(db_session, test_user)
    await create_phone_number()

    async with telephony_mcp.session_manager.run():
        async with (
            _http_client(app, {"Authorization": f"Bearer {key}"}) as http_client,
            streamable_http_client("http://localhost/mcp", http_client=http_client) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()

            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == EXPECTED_TOOLS

            assistants = await session.call_tool("list_assistants", {})
            assert assistants.is_error is False
            assert test_assistant.name in assistants.content[0].text

            with patch("src.services.dial.process_call_task") as task:
                task.kiq = AsyncMock()
                placed = await session.call_tool(
                    "make_call", {"called_number": "+79991234567", "assistant_id": str(test_assistant.id)}
                )
            assert placed.is_error is False
            assert "queued" in placed.content[0].text
            task.kiq.assert_awaited_once()

            blocked = await session.call_tool(
                "make_call", {"called_number": "+12025551234", "assistant_id": str(test_assistant.id)}
            )
            assert blocked.is_error is True

        async with _http_client(app, {"Authorization": f"Bearer {key}"}) as bad_host_client:
            resp = await bad_host_client.post(
                "/mcp/", headers={"Host": "evil.example"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}
            )
        assert resp.status_code == 421

        with pytest.raises(Exception):  # noqa: B017 — any failure is acceptable; the point is it does NOT connect
            async with (
                _http_client(app, {}) as http_client,
                streamable_http_client("http://localhost/mcp", http_client=http_client) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()


async def test_the_key_the_rest_api_reads_from_x_api_key_opens_an_mcp_session(db_session, test_user):
    app = FastAPI()
    app.mount("/mcp", build_mcp_app())
    key = await _api_key(db_session, test_user)

    async with (
        telephony_mcp.session_manager.run(),
        _http_client(app, {"X-API-Key": key}) as http_client,
        streamable_http_client("http://localhost/mcp", http_client=http_client) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()

    assert {t.name for t in tools.tools} == EXPECTED_TOOLS


async def test_a_demoted_key_can_no_longer_place_calls(test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.VIEWER,
            email_verified=True,
        )
    )

    with pytest.raises(PermissionError) as exc_info:
        await make_call(called_number="+79991234567", assistant_id=uuid4())

    assert "read-only" in str(exc_info.value)


async def test_a_viewer_can_still_read(test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.VIEWER,
            email_verified=True,
        )
    )
    assert await list_calls(limit=1) == []


@pytest.mark.parametrize("role", [WorkspaceRoleEnum.MEMBER, WorkspaceRoleEnum.ADMIN, WorkspaceRoleEnum.OWNER])
async def test_member_and_above_may_still_call(test_user, role):
    _principal_ctx.set(McpPrincipal(workspace_id=test_user.workspace_id, role=role, email_verified=True))

    with (
        patch("src.mcp_server.place_outbound_call", new=AsyncMock(side_effect=NoPhoneNumber())),
        pytest.raises(Exception) as exc_info,
    ):
        await make_call(called_number="+79991234567", assistant_id=uuid4())

    assert not isinstance(exc_info.value, PermissionError)


async def test_the_annotation_is_what_arms_the_guard(test_user, mcp_probe_tools):
    ran: list[str] = []

    @workspace_tool(annotations=ToolAnnotations(readOnlyHint=False))
    async def probe_writer() -> None:
        ran.append("writer")

    @workspace_tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def probe_reader() -> None:
        ran.append("reader")

    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.VIEWER,
            email_verified=True,
        )
    )

    await probe_reader()
    with pytest.raises(PermissionError):
        await probe_writer()

    assert ran == ["reader"]


async def test_an_unannotated_tool_counts_as_a_write(test_user, mcp_probe_tools):
    @workspace_tool(annotations=ToolAnnotations())
    async def probe_unannotated() -> None:
        return None

    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.VIEWER,
            email_verified=True,
        )
    )
    with pytest.raises(PermissionError):
        await probe_unannotated()


async def test_mcp_refuses_to_dial_for_an_unconfirmed_account(test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=False,
        )
    )

    with pytest.raises(PermissionError, match="email"):
        await make_call(called_number="+79001234567", assistant_id=str(uuid4()))


async def test_mcp_reads_stay_open_for_an_unconfirmed_account(test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=False,
        )
    )

    assert await list_assistants() is not None
    assert await list_calls() is not None


async def test_the_api_key_principal_carries_the_verification_fact(db_session, test_user):
    async with redis_context() as redis:
        _key, raw_key = await APIKeyService(db_session, redis).create_api_key(
            test_user.workspace_id,
            "probe",
            test_user.user.id,
        )

    resolved = await resolve_workspace_from_api_key(raw_key)

    assert resolved is not None
    assert resolved.email_verified is True


async def test_the_api_key_principal_reports_an_unconfirmed_owner(db_session, create_test_user):
    user = await create_test_user(email_verified=False)
    async with redis_context() as redis:
        _key, raw_key = await APIKeyService(db_session, redis).create_api_key(user.workspace_id, "probe", user.user.id)

    resolved = await resolve_workspace_from_api_key(raw_key)

    assert resolved is not None
    assert resolved.email_verified is False


async def test_a_retried_make_call_does_not_place_a_second_real_call(test_assistant, create_phone_number, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        first = await make_call(called_number="+79991234567", assistant_id=test_assistant.id)
        second = await make_call(called_number="+79991234567", assistant_id=test_assistant.id)

    assert first.call_id == second.call_id
    mock_task.kiq.assert_awaited_once()


async def test_a_different_number_is_never_folded_into_the_replay(test_assistant, create_phone_number, test_user):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    await create_phone_number()
    with patch("src.services.dial.process_call_task") as mock_task:
        mock_task.kiq = AsyncMock()
        first = await make_call(called_number="+79991234567", assistant_id=test_assistant.id)
        other = await make_call(called_number="+79991234599", assistant_id=test_assistant.id)

    assert first.call_id != other.call_id
    assert mock_task.kiq.await_count == 2


async def test_an_unexpected_failure_never_reaches_the_model_verbatim(test_user, test_assistant):
    _principal_ctx.set(
        McpPrincipal(
            workspace_id=test_user.workspace_id,
            role=WorkspaceRoleEnum.OWNER,
            email_verified=True,
        )
    )
    secret = "INSERT INTO calls (system_prompt) VALUES ('workspace secret')"

    with (
        patch("src.mcp_server.place_outbound_call", AsyncMock(side_effect=RuntimeError(secret))),
        pytest.raises(ValueError) as raised,
    ):
        await make_call(called_number="+79991234567", assistant_id=str(test_assistant.id))

    assert secret not in str(raised.value)
    assert "workspace secret" not in str(raised.value)
