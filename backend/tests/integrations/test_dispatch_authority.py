import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx2
import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum, IntegrationProviderEnum
from src.enums.telephony import CallDirectionEnum
from src.integrations import dispatch, registry
from src.integrations.base import IntegrationContext, IntegrationOutcome, IntegrationOutcomeUnknownError
from src.integrations.bitrix24.client import Bitrix24Client


@pytest.mark.parametrize("invalidate_at", ["resolved", "credentials", "closed", "prepared", None])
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

    async def resolve(db, workspace_id, tool_name, enabled_connection_ids):
        nonlocal current
        stages.append("resolved")
        if invalidate_at == "resolved":
            current = False
        return connection

    async def load(db, workspace_id, connection_id):
        nonlocal current
        stages.append("credentials")
        if invalidate_at == "credentials":
            current = False
        return context

    async def execute(captured, name, arguments):
        nonlocal current
        assert captured.direction == CallDirectionEnum.INCOMING
        assert captured.connection_id == context.connection_id
        assert name == "bitrix24_create_lead"
        assert arguments == {"TITLE": "Test"}
        stages.append("vendor")
        current = False
        return IntegrationOutcome.written("saved", "501")

    spec = replace(registry.get(IntegrationProviderEnum.BITRIX24), executor=execute)
    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(dispatch, "resolve_connection_for_tool", resolve)
    monkeypatch.setattr(dispatch, "load_integration_context", load)
    monkeypatch.setattr(registry, "find_by_tool_name", lambda name: spec)
    prepared = await dispatch.prepare_integration_tool(
        context.workspace_id,
        "bitrix24_create_lead",
        None,
        CallDirectionEnum.INCOMING,
        lambda: current,
    )
    if isinstance(prepared, IntegrationContext):
        if invalidate_at == "prepared":
            current = False
        outcome = await dispatch.dispatch_integration_tool(
            prepared,
            "bitrix24_create_lead",
            {"TITLE": "Test"},
            lambda: current,
        )
    else:
        outcome = prepared
    if invalidate_at is None:
        assert isinstance(outcome, IntegrationOutcome)
        assert outcome.status == IntegrationOutcomeStatusEnum.CONFIRMED
        assert outcome.external_ref == "501"
        assert stages == ["resolved", "credentials", "vendor"]
        assert current is False
    else:
        assert outcome is None
        assert "vendor" not in stages
        if invalidate_at == "resolved":
            assert stages == ["resolved"]
        else:
            assert stages == ["resolved", "credentials"]


@pytest.mark.parametrize("invalidate_at", ["entry", "loaded", "closed", None])
async def test_refresh_rechecks_origin_and_preserves_exact_scope(monkeypatch, invalidate_at):
    current = invalidate_at != "entry"
    stages = []
    pinned = IntegrationContext(
        uuid4(),
        uuid4(),
        IntegrationProviderEnum.YCLIENTS,
        "Pinned",
        {"company_id": 7301},
        {"user_token": "scope-a"},
        CallDirectionEnum.INCOMING,
    )
    refreshed = replace(pinned, display_name="Renamed", direction=None)

    @asynccontextmanager
    async def db_context():
        nonlocal current
        stages.append("opened")
        yield MagicMock()
        stages.append("closed")
        if invalidate_at == "closed":
            current = False

    async def load(db, workspace_id, connection_id):
        nonlocal current
        assert workspace_id == pinned.workspace_id
        assert connection_id == pinned.connection_id
        stages.append("loaded")
        if invalidate_at == "loaded":
            current = False
        return refreshed

    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(dispatch, "load_integration_context", load)
    result = await dispatch.refresh_integration_context(pinned, lambda: current)
    assert stages == ([] if invalidate_at == "entry" else ["opened", "loaded", "closed"])
    if invalidate_at is None:
        assert result == replace(refreshed, direction=CallDirectionEnum.INCOMING)
        assert result is not pinned
    else:
        assert result is None


@pytest.mark.parametrize("changed", ["provider", "config", "credentials"])
async def test_refresh_refuses_changed_catalog_scope(monkeypatch, changed):
    pinned = IntegrationContext(
        uuid4(),
        uuid4(),
        IntegrationProviderEnum.YCLIENTS,
        "Pinned",
        {"company_id": 7301},
        {"user_token": "scope-a"},
        CallDirectionEnum.INCOMING,
    )
    changes = {
        "provider": IntegrationProviderEnum.BITRIX24,
        "config": {"company_id": 7399},
        "credentials": {"user_token": "scope-b"},
    }

    @asynccontextmanager
    async def db_context():
        yield MagicMock()

    load = AsyncMock(return_value=replace(pinned, **{changed: changes[changed]}))
    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(dispatch, "load_integration_context", load)
    assert await dispatch.refresh_integration_context(pinned, lambda: True) is None
    load.assert_awaited_once()
    assert load.await_args.args[1:] == (pinned.workspace_id, pinned.connection_id)


@pytest.mark.parametrize("failure_at", ["opened", "loaded", "closed"])
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError], ids=["ordinary-error", "cancelled"])
async def test_refresh_contains_ordinary_errors_and_propagates_cancellation(monkeypatch, failure_at, failure):
    pinned = IntegrationContext(uuid4(), uuid4(), IntegrationProviderEnum.YCLIENTS, "Pinned", {}, {}, None)
    stages = []

    def stage(name):
        stages.append(name)
        if name == failure_at:
            raise failure()

    @asynccontextmanager
    async def db_context():
        stage("opened")
        yield MagicMock()
        stage("closed")

    async def load(db, workspace_id, connection_id):
        stage("loaded")
        return pinned

    monkeypatch.setattr(dispatch, "db_context", db_context)
    monkeypatch.setattr(dispatch, "load_integration_context", load)
    if failure is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await dispatch.refresh_integration_context(pinned, lambda: True)
    else:
        assert await dispatch.refresh_integration_context(pinned, lambda: True) is None
    assert stages[-1] == failure_at


@pytest.mark.parametrize("malformed", [False, {}, None])
async def test_receipt_unknown_survives_native_dispatch(monkeypatch, malformed):
    requests = []
    ctx = IntegrationContext(uuid4(), uuid4(), IntegrationProviderEnum.BITRIX24, "Test", {}, {}, None)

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

    spec = replace(registry.get(IntegrationProviderEnum.BITRIX24), executor=execute)
    monkeypatch.setattr(registry, "find_by_tool_name", lambda name: spec)
    with pytest.raises(IntegrationOutcomeUnknownError):
        await dispatch.dispatch_integration_tool(ctx, "bitrix24_create_lead", {}, lambda: True)
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.path.endswith("/crm.lead.add.json")


async def test_unexpected_exception_after_external_write_is_not_a_decline(monkeypatch):
    effects = []
    current = True
    ctx = IntegrationContext(uuid4(), uuid4(), IntegrationProviderEnum.BITRIX24, "Test", {}, {}, None)

    async def execute(context, name, arguments):
        nonlocal current
        effects.append("501")
        current = False
        raise ValueError("formatting failed after write")

    spec = replace(registry.get(IntegrationProviderEnum.BITRIX24), executor=execute)
    monkeypatch.setattr(registry, "find_by_tool_name", lambda name: spec)
    with pytest.raises(IntegrationOutcomeUnknownError):
        await dispatch.dispatch_integration_tool(ctx, "bitrix24_create_lead", {}, lambda: current)
    assert effects == ["501"]


@pytest.mark.parametrize("invalidate_after_resolve", [False, True])
async def test_multiple_provider_connections_refuse_instead_of_selecting_by_age(monkeypatch, invalidate_after_resolve):
    current = True
    db = MagicMock()
    rows = MagicMock()
    rows.scalars.return_value.all.return_value = [MagicMock(), MagicMock()]

    async def execute(statement):
        nonlocal current
        current = not invalidate_after_resolve
        return rows

    @asynccontextmanager
    async def db_context():
        yield db

    db.execute = AsyncMock(side_effect=execute)
    monkeypatch.setattr(dispatch, "db_context", db_context)
    outcome = await dispatch.prepare_integration_tool(uuid4(), "bitrix24_create_lead", None, None, lambda: current)
    if invalidate_after_resolve:
        assert outcome is None
    else:
        assert isinstance(outcome, IntegrationOutcome)
        assert outcome.status == IntegrationOutcomeStatusEnum.DECLINED
        assert "филиал" in outcome.text


def test_withheld_and_unknown_native_names_do_not_resolve():
    assert registry.find_by_tool_name("iiko_book_table") is None
    assert registry.find_by_tool_name("bitrix24_unknown_write") is None


@pytest.mark.parametrize(
    "tool_name", ["iiko_book_table", "bitrix24_unknown_write", "yclients_book_appointment", "bitrix24_create_lead"]
)
async def test_dispatch_requires_an_exact_tool_name_from_the_captured_provider(monkeypatch, tool_name):
    records = []
    context = IntegrationContext(uuid4(), uuid4(), IntegrationProviderEnum.BITRIX24, "Test", {}, {}, None)

    async def execute(captured, name, arguments):
        records.append("501")
        return IntegrationOutcome.written("saved", "501")

    for provider in (IntegrationProviderEnum.YCLIENTS, IntegrationProviderEnum.BITRIX24):
        spec = replace(registry.get(provider), executor=execute)
        monkeypatch.setitem(registry.PROVIDERS, spec.provider, spec)

    outcome = await dispatch.dispatch_integration_tool(context, tool_name, {}, lambda: True)

    if tool_name == "bitrix24_create_lead":
        assert isinstance(outcome, IntegrationOutcome)
        assert outcome.status == IntegrationOutcomeStatusEnum.CONFIRMED
        assert outcome.external_ref == "501"
        assert records == ["501"]
    else:
        assert outcome is None
        assert records == []
