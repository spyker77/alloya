from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationBusinessError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationOutcomeUnknownError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.crypto import get_default_crypto
from src.integrations.dispatch import dispatch_integration_tool, resolve_connection_for_tool
from src.models.integration import IntegrationConnection
from src.utils.time_utils import utcnow


@pytest.fixture
def always_current():
    return lambda: True


async def _make_connection(
    db_session,
    workspace_id: UUID,
    provider: IntegrationProviderEnum = IntegrationProviderEnum.YCLIENTS,
    external_account_id: str | None = None,
    status: IntegrationStatusEnum = IntegrationStatusEnum.ACTIVE,
) -> IntegrationConnection:
    if external_account_id is None:
        external_account_id = f"acct-{uuid4()}"
    crypto = get_default_crypto()
    ciphertext, version = crypto.encrypt({"user_token": "secret"})
    connection = IntegrationConnection(
        workspace_id=workspace_id,
        provider=provider,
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


async def test_dispatch_returns_none_for_unknown_tool(
    always_current,
    db_session,
    test_user,
    integration_crypto_keys,
    clean_integration_registry,
):
    result = await dispatch_integration_tool(
        test_user.workspace_id,
        "end_call",
        {},
        enabled_connection_ids=None,
        direction=None,
        is_current=always_current,
    )
    assert result is None


async def test_dispatch_happy_path(
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    spec = fake_integration_spec_factory(executor_result="Бронь подтверждена.")
    registry.register(spec)
    await _make_connection(db_session, test_user.workspace_id)

    result = await dispatch_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        {"service_id": 42},
        enabled_connection_ids=None,
        direction=None,
        is_current=always_current,
    )
    assert result.text == "Бронь подтверждена."


async def test_dispatch_with_no_active_connection_returns_apology(
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    result = await dispatch_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        {},
        enabled_connection_ids=None,
        direction=None,
        is_current=always_current,
    )
    assert result is not None
    assert "yclients" not in result.text.lower()  # the CALLER hears this — never leak the vendor slug
    assert "сотруднику" in result.text.lower()


@pytest.mark.parametrize(
    "exc,expected_substring,expected_status,expects_last_error",
    [
        (
            IntegrationAuthError("token expired"),
            "сотрудник",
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
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    exc,
    expected_substring,
    expected_status,
    expects_last_error,
):
    spec = fake_integration_spec_factory(executor_result=exc)
    registry.register(spec)
    connection = await _make_connection(db_session, test_user.workspace_id)

    if type(exc) in (IntegrationError, ValueError):
        with pytest.raises(IntegrationOutcomeUnknownError):
            await dispatch_integration_tool(
                test_user.workspace_id,
                "yclients_book_appointment",
                {},
                None,
                None,
                always_current,
            )
        await db_session.refresh(connection)
        assert connection.status == IntegrationStatusEnum.ACTIVE
        assert connection.last_error is None
        return

    result = await dispatch_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        {},
        enabled_connection_ids=None,
        direction=None,
        is_current=always_current,
    )

    assert result is not None
    if expected_substring:
        assert expected_substring in result.text.lower()
    await db_session.refresh(connection)
    assert connection.status == expected_status
    if expects_last_error:
        assert connection.last_error is not None


@pytest.mark.parametrize(
    "exc,diagnostic",
    [
        (IntegrationConfigError("missing required field"), "missing required field"),
        (IntegrationNotFoundError("appointment 42"), "appointment 42"),
    ],
)
async def test_dispatch_keeps_english_diagnostics_out_of_model_text(
    always_current,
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
    await _make_connection(db_session, test_user.workspace_id)

    result = await dispatch_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        {},
        enabled_connection_ids=None,
        direction=None,
        is_current=always_current,
    )

    assert result is not None
    assert diagnostic not in result.text


async def test_resolve_respects_enabled_connection_ids_allowlist(
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    other_account = await _make_connection(db_session, test_user.workspace_id, external_account_id="acct-A")
    enabled = await _make_connection(db_session, test_user.workspace_id, external_account_id="acct-B")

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
    always_current,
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
        status=IntegrationStatusEnum.NEEDS_REAUTH,
    )
    found = await resolve_connection_for_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
    )
    assert found is None


@pytest.mark.parametrize(
    "load_error,expected_substring",
    [
        (IntegrationAuthError("cannot decrypt"), "сотрудник"),
        (LookupError("connection vanished"), "недоступна"),
    ],
)
async def test_dispatch_load_context_errors(
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    load_error,
    expected_substring,
):
    registry.register(fake_integration_spec_factory())
    await _make_connection(db_session, test_user.workspace_id)

    with patch(
        "src.integrations.dispatch.load_integration_context",
        new=AsyncMock(side_effect=load_error),
    ):
        result = await dispatch_integration_tool(
            test_user.workspace_id,
            "yclients_book_appointment",
            {},
            enabled_connection_ids=None,
            direction=None,
            is_current=always_current,
        )

    assert result is not None
    assert expected_substring in result.text.lower()


async def test_resolve_empty_allowlist_returns_none(
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    await _make_connection(db_session, test_user.workspace_id)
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
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    failure,
):
    registry.register(fake_integration_spec_factory(executor_result=failure))
    await _make_connection(db_session, test_user.workspace_id)

    result = await dispatch_integration_tool(
        test_user.workspace_id,
        "yclients_book_appointment",
        {"service_id": 42},
        enabled_connection_ids=None,
        direction=None,
        is_current=always_current,
    )

    assert result is not None
    assert result.text
    assert result.wrote is False
    assert result.external_ref is None


async def test_a_transient_failure_propagates_instead_of_claiming_nothing_happened(
    always_current,
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory(executor_result=IntegrationTransientError("upstream down")))
    connection = await _make_connection(db_session, test_user.workspace_id)

    with pytest.raises(IntegrationTransientError):
        await dispatch_integration_tool(
            test_user.workspace_id, "yclients_book_appointment", {"service_id": 42}, None, None, always_current
        )

    await db_session.refresh(connection)
    assert connection.status == IntegrationStatusEnum.ACTIVE  # transient is not the connection's fault
    assert connection.last_error is None


def test_no_provider_ships_without_a_behavioral_fake():
    behaviorally_gated = {IntegrationProviderEnum.YCLIENTS}
    shipped = {spec.provider for spec in registry.all_providers() if spec.ready}
    assert shipped <= behaviorally_gated
