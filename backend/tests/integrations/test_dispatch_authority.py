from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx2
import pytest

from src.enums.integration import IntegrationProviderEnum
from src.enums.telephony import CallDirectionEnum
from src.integrations import dispatch, registry
from src.integrations.base import IntegrationContext, IntegrationOutcome, IntegrationOutcomeUnknownError
from src.integrations.bitrix24.client import Bitrix24Client


@pytest.mark.parametrize("invalidate_at", ["resolved", "credentials", "closed", None])
async def test_native_dispatch_rechecks_origin_at_every_admission_boundary(monkeypatch, invalidate_at):
    current = True
    stages = []
    connection = MagicMock(id=uuid4())
    context = IntegrationContext(uuid4(), connection.id, IntegrationProviderEnum.BITRIX24, "Test", {}, {}, None)

    @asynccontextmanager
    async def db_context():
        nonlocal current
        yield MagicMock()
        if invalidate_at == "closed":
            current = False

    async def resolve(*args):
        nonlocal current
        stages.append("resolved")
        if invalidate_at == "resolved":
            current = False
        return connection

    async def load(*args):
        nonlocal current
        stages.append("credentials")
        if invalidate_at == "credentials":
            current = False
        return context

    async def execute(captured, name, arguments):
        nonlocal current
        assert captured.direction == CallDirectionEnum.INCOMING
        stages.append("vendor")
        current = False
        return IntegrationOutcome.written("saved", "501")

    spec = replace(registry.get(IntegrationProviderEnum.BITRIX24), executor=execute)
    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(dispatch, "resolve_connection_for_tool", resolve)
    monkeypatch.setattr(dispatch, "load_integration_context", load)
    monkeypatch.setattr(registry, "find_by_tool_name", lambda name: spec)
    outcome = await dispatch.dispatch_integration_tool(
        context.workspace_id,
        "bitrix24_create_lead",
        {},
        None,
        CallDirectionEnum.INCOMING,
        lambda: current,
    )
    if invalidate_at is None:
        assert outcome.external_ref == "501"
        assert stages == ["resolved", "credentials", "vendor"]
    else:
        assert outcome is None
        assert "vendor" not in stages
        if invalidate_at == "resolved":
            assert stages == ["resolved"]


@pytest.mark.parametrize("malformed", [False, {}, None])
async def test_receipt_unknown_survives_native_dispatch(monkeypatch, malformed):
    requests = []
    ctx = IntegrationContext(uuid4(), uuid4(), IntegrationProviderEnum.BITRIX24, "Test", {}, {}, None)

    @asynccontextmanager
    async def db_context():
        yield MagicMock()

    def handle(request):
        requests.append(request)
        return httpx2.Response(200, json={"result": malformed})

    client = Bitrix24Client(
        "https://acme.bitrix24.ru/rest/12/abcdef0123456789/",
        transport=httpx2.MockTransport(handle),
    )

    async def execute(context, name, arguments):
        receipt = await client.add_lead({"TITLE": "Test"})
        return IntegrationOutcome.written("saved", str(receipt))

    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(
        dispatch,
        "resolve_connection_for_tool",
        AsyncMock(return_value=MagicMock(id=ctx.connection_id)),
    )
    monkeypatch.setattr(dispatch, "load_integration_context", AsyncMock(return_value=ctx))
    spec = replace(registry.get(IntegrationProviderEnum.BITRIX24), executor=execute)
    monkeypatch.setattr(registry, "find_by_tool_name", lambda name: spec)
    with pytest.raises(IntegrationOutcomeUnknownError):
        await dispatch.dispatch_integration_tool(ctx.workspace_id, "bitrix24_create_lead", {}, None, None, lambda: True)
    assert len(requests) == 1


async def test_unexpected_exception_after_external_write_is_not_a_decline(monkeypatch):
    effects = []
    ctx = IntegrationContext(uuid4(), uuid4(), IntegrationProviderEnum.BITRIX24, "Test", {}, {}, None)

    @asynccontextmanager
    async def db_context():
        yield MagicMock()

    async def execute(context, name, arguments):
        effects.append("501")
        raise ValueError("formatting failed after write")

    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(
        dispatch,
        "resolve_connection_for_tool",
        AsyncMock(return_value=MagicMock(id=ctx.connection_id)),
    )
    monkeypatch.setattr(dispatch, "load_integration_context", AsyncMock(return_value=ctx))
    spec = replace(registry.get(IntegrationProviderEnum.BITRIX24), executor=execute)
    monkeypatch.setattr(registry, "find_by_tool_name", lambda name: spec)
    with pytest.raises(IntegrationOutcomeUnknownError):
        await dispatch.dispatch_integration_tool(ctx.workspace_id, "bitrix24_create_lead", {}, None, None, lambda: True)
    assert effects == ["501"]


async def test_multiple_provider_connections_refuse_instead_of_selecting_by_age():
    db = MagicMock()
    rows = MagicMock()
    rows.scalars.return_value.all.return_value = [MagicMock(), MagicMock()]
    db.execute = AsyncMock(return_value=rows)
    with pytest.raises(dispatch.IntegrationConfigError):
        await dispatch.resolve_connection_for_tool(db, uuid4(), "bitrix24_create_lead", None)


def test_withheld_and_unknown_native_names_do_not_resolve():
    assert registry.find_by_tool_name("iiko_book_table") is None
    assert registry.find_by_tool_name("bitrix24_unknown_write") is None
