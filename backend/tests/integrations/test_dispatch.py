import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from src.enums.integration import IntegrationOutcomeStatusEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.enums.telephony import CallDirectionEnum
from src.infrastructure.db import db_context
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationOutcome,
    IntegrationOutcomeUnknownError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.crypto import get_default_crypto
from src.integrations.dispatch import dispatch_integration_tool, prepare_integration_tool, resolve_connection_for_tool
from src.models.integration import IntegrationConnection
from src.utils.time_utils import utcnow


def _always_current() -> bool:
    return True


async def _make_connection(
    db_session,
    workspace_id: UUID,
    external_account_id: str | None,
    status: IntegrationStatusEnum,
) -> IntegrationConnection:
    if external_account_id is None:
        external_account_id = f"acct-{uuid4()}"
    crypto = get_default_crypto()
    ciphertext, version = crypto.encrypt({"user_token": "secret"})
    connection = IntegrationConnection(
        workspace_id=workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Test Connection",
        external_account_id=external_account_id,
        external_account_name="Acct",
        auth_type="static_token",
        encrypted_credentials=ciphertext,
        encryption_key_version=version,
        config={},
        status=status,
        last_health_check_at=utcnow(),
    )
    db_session.add(connection)
    await db_session.flush()
    return connection


async def _prepare_and_dispatch(
    workspace_id: UUID,
    tool_name: str,
    arguments: dict[str, Any],
    enabled_connection_ids: list[UUID] | None,
    direction: CallDirectionEnum | None,
    is_current: Callable[[], bool],
) -> IntegrationOutcome | None:
    context = await prepare_integration_tool(workspace_id, tool_name, enabled_connection_ids, direction, is_current)
    assert isinstance(context, IntegrationContext)
    return await dispatch_integration_tool(context, tool_name, arguments, is_current)


async def test_prepare_returns_none_for_unknown_tool(
    db_session,
    test_user,
    integration_crypto_keys,
    clean_integration_registry,
):
    result = await prepare_integration_tool(
        test_user.workspace_id,
        "end_call",
        enabled_connection_ids=None,
        direction=None,
        is_current=_always_current,
    )
    assert result is None


async def test_dispatch_happy_path(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    spec = fake_integration_spec_factory(executor_result="Бронь подтверждена.")
    registry.register(spec)
    await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)

    result = await _prepare_and_dispatch(
        test_user.workspace_id,
        "yclients_book_appointment",
        {"service_id": 42},
        enabled_connection_ids=None,
        direction=None,
        is_current=_always_current,
    )
    assert result is not None
    assert result.status == IntegrationOutcomeStatusEnum.CONFIRMED
    assert result.text == "Бронь подтверждена."


async def test_prepare_with_no_active_connection_returns_apology(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    result = await prepare_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        enabled_connection_ids=None,
        direction=None,
        is_current=_always_current,
    )
    assert isinstance(result, IntegrationOutcome)
    assert result.status == IntegrationOutcomeStatusEnum.DECLINED
    assert "yclients" not in result.text.lower()
    assert "недоступна" in result.text.lower()
    assert "сотрудник" not in result.text.lower()


@pytest.mark.parametrize("writes_external", [False, True])
@pytest.mark.parametrize(
    "exc,expected_substring,expected_status,expects_last_error",
    [
        (
            IntegrationAuthError("token expired"),
            "не получается",
            IntegrationStatusEnum.NEEDS_REAUTH,
            True,
        ),
        (
            IntegrationRateLimitError("slow down", retry_after_seconds=42),
            "42",
            IntegrationStatusEnum.ACTIVE,
            False,
        ),
        (
            IntegrationConfigError("missing required field"),
            "не получается",
            IntegrationStatusEnum.ACTIVE,
            False,
        ),
        (
            IntegrationNotFoundError("appointment 42"),
            "ничего подходящего не найдено",
            IntegrationStatusEnum.ACTIVE,
            False,
        ),
        (
            IntegrationError("something opaque broke"),
            "",
            IntegrationStatusEnum.ERROR,
            True,
        ),
        (
            ValueError("totally unexpected"),
            "",
            IntegrationStatusEnum.ERROR,
            True,
        ),
    ],
)
async def test_dispatch_error_paths(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    exc,
    expected_substring,
    expected_status,
    expects_last_error,
    writes_external,
):
    spec = fake_integration_spec_factory(executor_result=exc)
    tool_name = "yclients_book_appointment" if writes_external else "yclients_search_services"
    spec = replace(spec, tools=(replace(spec.tools[0], name=tool_name, writes_external=writes_external),))
    registry.register(spec)
    connection = await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)

    if writes_external and type(exc) in (IntegrationError, ValueError):
        with pytest.raises(IntegrationOutcomeUnknownError):
            await _prepare_and_dispatch(
                test_user.workspace_id,
                tool_name,
                {},
                None,
                None,
                _always_current,
            )
        await db_session.refresh(connection)
        assert connection.status == IntegrationStatusEnum.ACTIVE
        assert connection.last_error is None
        return

    result = await _prepare_and_dispatch(
        test_user.workspace_id,
        tool_name,
        {},
        enabled_connection_ids=None,
        direction=None,
        is_current=_always_current,
    )

    assert result is not None
    assert result.status == IntegrationOutcomeStatusEnum.DECLINED
    if expected_substring:
        assert expected_substring in result.text.lower()
    assert "сотрудник" not in result.text.lower()
    assert "передадут" not in result.text.lower()
    await db_session.refresh(connection)
    assert connection.status == expected_status
    assert (connection.last_error is not None) == expects_last_error


@pytest.mark.parametrize(
    "exc,diagnostic",
    [
        (IntegrationConfigError("missing required field"), "missing required field"),
        (IntegrationNotFoundError("appointment 42"), "appointment 42"),
    ],
)
async def test_dispatch_keeps_english_diagnostics_out_of_model_text(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    exc,
    diagnostic,
):
    spec = fake_integration_spec_factory(executor_result=exc)
    registry.register(spec)
    await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)

    result = await _prepare_and_dispatch(
        test_user.workspace_id,
        "yclients_book_appointment",
        {},
        enabled_connection_ids=None,
        direction=None,
        is_current=_always_current,
    )

    assert result is not None
    assert diagnostic not in result.text


async def test_resolve_respects_enabled_connection_ids_allowlist(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    other_account = await _make_connection(db_session, test_user.workspace_id, "acct-A", IntegrationStatusEnum.ACTIVE)
    enabled = await _make_connection(db_session, test_user.workspace_id, "acct-B", IntegrationStatusEnum.ACTIVE)

    found = await resolve_connection_for_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
        [enabled.id],
    )
    assert found is not None
    assert found.id == enabled.id
    assert found.id != other_account.id


async def test_resolve_ignores_inactive_connections(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    await _make_connection(
        db_session,
        test_user.workspace_id,
        None,
        status=IntegrationStatusEnum.NEEDS_REAUTH,
    )
    found = await resolve_connection_for_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
    )
    assert found is None


@pytest.mark.parametrize("invalidate_after_load", [False, True])
@pytest.mark.parametrize(
    "load_error,expected_substring",
    [
        (IntegrationAuthError("cannot decrypt"), "не получается"),
        (LookupError("connection vanished"), "недоступна"),
    ],
)
async def test_prepare_load_context_errors(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    load_error,
    expected_substring,
    invalidate_after_load,
):
    registry.register(fake_integration_spec_factory())
    connection = await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)
    current = True

    async def load(db, workspace_id, connection_id):
        nonlocal current
        current = not invalidate_after_load
        raise load_error

    with patch(
        "src.integrations.dispatch.load_integration_context",
        new=AsyncMock(side_effect=load),
    ):
        result = await prepare_integration_tool(
            test_user.workspace_id,
            "yclients_book_appointment",
            enabled_connection_ids=None,
            direction=None,
            is_current=lambda: current,
        )

    await db_session.refresh(connection)
    if invalidate_after_load:
        assert result is None
        assert connection.status == IntegrationStatusEnum.ACTIVE
        assert connection.last_error is None
    else:
        assert isinstance(result, IntegrationOutcome)
        assert result.status == IntegrationOutcomeStatusEnum.DECLINED
        assert expected_substring in result.text.lower()
        assert "сотрудник" not in result.text.lower()
        if isinstance(load_error, IntegrationAuthError):
            assert connection.status == IntegrationStatusEnum.NEEDS_REAUTH
            assert connection.last_error == str(load_error)
        else:
            assert connection.status == IntegrationStatusEnum.ACTIVE
            assert connection.last_error is None


async def test_resolve_empty_allowlist_returns_none(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)
    found = await resolve_connection_for_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
        [],
    )
    assert found is None


@pytest.mark.parametrize(
    "failure",
    [
        IntegrationBusinessError("Это время уже заняли — предложи другое свободное время."),
        IntegrationConfigError("bad field"),
        IntegrationRateLimitError("slow down"),
        IntegrationNotFoundError("gone"),
    ],
)
async def test_no_failure_path_ever_reports_a_write(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    failure,
):
    registry.register(fake_integration_spec_factory(executor_result=failure))
    await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)

    result = await _prepare_and_dispatch(
        test_user.workspace_id,
        "yclients_book_appointment",
        {"service_id": 42},
        enabled_connection_ids=None,
        direction=None,
        is_current=_always_current,
    )

    assert result is not None
    assert result.text
    assert result.status == IntegrationOutcomeStatusEnum.DECLINED
    assert result.wrote is False
    assert result.external_ref is None


async def test_a_transient_failure_propagates_instead_of_claiming_nothing_happened(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory(executor_result=IntegrationTransientError("upstream down")))
    connection = await _make_connection(db_session, test_user.workspace_id, None, IntegrationStatusEnum.ACTIVE)

    with pytest.raises(IntegrationTransientError):
        await _prepare_and_dispatch(
            test_user.workspace_id, "yclients_book_appointment", {"service_id": 42}, None, None, _always_current
        )

    await db_session.refresh(connection)
    assert connection.status == IntegrationStatusEnum.ACTIVE
    assert connection.last_error is None


async def test_whole_executor_deadline_preserves_write_uncertainty_and_read_refusal(
    fake_integration_spec_factory,
    clean_integration_registry,
    monkeypatch,
):
    monkeypatch.setattr("src.integrations.dispatch.INTEGRATION_EXECUTION_TIMEOUT_SECONDS", 0.01)
    base = fake_integration_spec_factory()

    async def check(writes):
        released = asyncio.Event()
        steps = []
        cleaned = []
        expected = (
            IntegrationOutcome.written("Запись подтверждена", "8419207")
            if writes
            else IntegrationOutcome.read("Услуги найдены")
        )

        async def execute(context, name, arguments):
            try:
                steps.append("lookup")
                await asyncio.sleep(0)
                steps.append("write" if writes else "read")
                await released.wait()
                return expected
            finally:
                cleaned.append(name)

        tool = replace(base.tools[0], writes_external=writes)
        spec = replace(base, tools=(tool,), executor=execute)
        registry.register(spec)
        registry.PROVIDERS[spec.provider] = spec
        context = IntegrationContext(uuid4(), uuid4(), spec.provider, "Филиал", {}, {}, None)
        async with asyncio.timeout(2):
            if writes:
                with pytest.raises(IntegrationOutcomeUnknownError) as failure:
                    await dispatch_integration_tool(context, tool.name, {}, _always_current)
                assert isinstance(failure.value.__cause__, TimeoutError)
            else:
                outcome = await dispatch_integration_tool(context, tool.name, {}, _always_current)
                assert outcome.status is IntegrationOutcomeStatusEnum.DECLINED
                assert outcome.text
                assert outcome.external_ref is None
        assert steps == ["lookup", "write" if writes else "read"]
        assert cleaned == [tool.name]
        released.set()
        assert await dispatch_integration_tool(context, tool.name, {}, _always_current) == expected
        assert cleaned == [tool.name, tool.name]

    for writes in (True, False):
        await check(writes)


async def test_native_executor_parent_cancellation_propagates(
    fake_integration_spec_factory,
    clean_integration_registry,
    monkeypatch,
):
    base = fake_integration_spec_factory()

    async def check(writes):
        entered = asyncio.Event()
        released = asyncio.Event()
        cleaned = []

        async def execute(context, name, arguments):
            try:
                entered.set()
                await released.wait()
                return IntegrationOutcome.written("Запись подтверждена", "8419207")
            finally:
                cleaned.append(name)

        tool = replace(base.tools[0], writes_external=writes)
        spec = replace(base, tools=(tool,), executor=execute)
        registry.register(spec)
        registry.PROVIDERS[spec.provider] = spec
        context = IntegrationContext(uuid4(), uuid4(), spec.provider, "Филиал", {}, {}, None)
        task = asyncio.create_task(dispatch_integration_tool(context, tool.name, {}, _always_current))
        try:
            async with asyncio.timeout(2):
                await entered.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert cleaned == [tool.name]
        finally:
            released.set()
            await asyncio.gather(task, return_exceptions=True)

    for writes in (True, False):
        await check(writes)


@pytest.mark.parametrize("mutation_before_prepare", [False, True])
async def test_dispatch_uses_captured_account_config_after_selection_changes(
    db_session,
    fresh_session_db,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    mutation_before_prepare,
):
    records = []

    async def execute(context: IntegrationContext, tool_name: str, arguments: dict[str, Any]) -> IntegrationOutcome:
        record_id = str(7000 + context.config["company_id"])
        records.append(
            {
                "connection_id": context.connection_id,
                "config": dict(context.config),
                "credentials": dict(context.credentials),
                "direction": context.direction,
                "tool_name": tool_name,
                "arguments": dict(arguments),
                "record_id": record_id,
            }
        )
        return IntegrationOutcome.written("Запись подтверждена", record_id)

    registry.register(replace(fake_integration_spec_factory(), executor=execute))
    account_a = await _make_connection(db_session, test_user.workspace_id, "501", IntegrationStatusEnum.ACTIVE)
    account_b = await _make_connection(db_session, test_user.workspace_id, "502", IntegrationStatusEnum.ACTIVE)
    config_a = {"company_id": 501, "timezone": "Europe/Moscow"}
    config_b = {"company_id": 502, "timezone": "Asia/Yekaterinburg"}
    account_a.config = dict(config_a)
    account_b.config = dict(config_b)
    crypto = get_default_crypto()
    account_b.encrypted_credentials, account_b.encryption_key_version = crypto.encrypt({"user_token": "account-b"})
    await db_session.flush()
    enabled_connection_ids = [account_a.id]
    captured = None
    if not mutation_before_prepare:
        captured = await prepare_integration_tool(
            test_user.workspace_id,
            "yclients_book_appointment",
            enabled_connection_ids,
            CallDirectionEnum.INCOMING,
            _always_current,
        )
        assert isinstance(captured, IntegrationContext)
        assert captured.connection_id == account_a.id
        assert captured.config == config_a
        assert captured.credentials == {"user_token": "secret"}

    enabled_connection_ids[:] = [account_b.id]
    account_a.config = {"company_id": 503, "timezone": "Asia/Novosibirsk"}
    account_a.encrypted_credentials, account_a.encryption_key_version = crypto.encrypt({"user_token": "rotated-a"})
    await db_session.flush()
    async with db_context() as db:
        changed_a = await db.get(IntegrationConnection, account_a.id)
        assert changed_a is not None
        assert changed_a.config == {"company_id": 503, "timezone": "Asia/Novosibirsk"}
        assert changed_a.encrypted_credentials == account_a.encrypted_credentials

    latest = await prepare_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        enabled_connection_ids,
        CallDirectionEnum.INCOMING,
        _always_current,
    )
    assert isinstance(latest, IntegrationContext)
    assert latest.connection_id == account_b.id
    assert latest.config == config_b
    assert latest.credentials == {"user_token": "account-b"}
    assert records == []
    if mutation_before_prepare:
        captured = latest
    assert isinstance(captured, IntegrationContext)

    outcome = await dispatch_integration_tool(
        captured,
        "yclients_book_appointment",
        {"service_id": 42},
        _always_current,
    )

    expected_account = account_b if mutation_before_prepare else account_a
    expected_config = config_b if mutation_before_prepare else config_a
    expected_credentials = {"user_token": "account-b" if mutation_before_prepare else "secret"}
    expected_record_id = str(7000 + expected_config["company_id"])
    assert records == [
        {
            "connection_id": expected_account.id,
            "config": expected_config,
            "credentials": expected_credentials,
            "direction": CallDirectionEnum.INCOMING,
            "tool_name": "yclients_book_appointment",
            "arguments": {"service_id": 42},
            "record_id": expected_record_id,
        }
    ]
    assert outcome is not None
    assert outcome.status == IntegrationOutcomeStatusEnum.CONFIRMED
    assert outcome.external_ref == expected_record_id


def test_no_provider_ships_without_a_behavioral_fake():
    behaviorally_gated = {IntegrationProviderEnum.YCLIENTS}
    shipped = {spec.provider for spec in registry.all_providers() if spec.ready}
    assert shipped <= behaviorally_gated
