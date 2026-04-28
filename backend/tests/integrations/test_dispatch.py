from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.integrations import registry
from src.integrations.base import (
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationNotFoundError,
    IntegrationRateLimitError,
    IntegrationTransientError,
)
from src.integrations.crypto import get_default_crypto
from src.integrations.dispatch import (
    dispatch_integration_tool,
    resolve_connection_for_tool,
)
from src.models.integration import IntegrationConnection
from src.utils.time_utils import utcnow


async def _make_connection(
    db_session,
    workspace_id: UUID,
    provider: IntegrationProviderEnum = IntegrationProviderEnum.YCLIENTS,
    external_account_id: str | None = None,
    status: IntegrationStatusEnum = IntegrationStatusEnum.ACTIVE,
) -> IntegrationConnection:
    # Unique account id per invocation unless a test explicitly pins one —
    # avoids unique-constraint collisions across parametrized cases when the
    # transaction hasn't fully rolled back yet.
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
    db_session, test_user, integration_crypto_keys, clean_integration_registry
):
    result = await dispatch_integration_tool(
        db_session,
        test_user.workspace_id,
        "end_call",
        {},
    )
    assert result is None


async def test_dispatch_happy_path(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    spec = fake_integration_spec_factory(executor_result="Бронь подтверждена.")
    registry.register(spec)
    await _make_connection(db_session, test_user.workspace_id)

    result = await dispatch_integration_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
        {"service_id": 42},
    )
    assert result == "Бронь подтверждена."


async def test_dispatch_with_no_active_connection_returns_apology(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    result = await dispatch_integration_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
        {},
    )
    assert result is not None
    assert "yclients" in result.lower()


@pytest.mark.parametrize(
    "exc,expected_substring,expected_status,expects_last_error",
    [
        (
            IntegrationAuthError("token expired"),
            "переподключите",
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
            "missing required field",
            IntegrationStatusEnum.ACTIVE,
            False,
        ),
        (
            IntegrationNotFoundError("appointment 42"),
            "appointment 42",
            IntegrationStatusEnum.ACTIVE,
            False,
        ),
        (
            IntegrationTransientError("network glitch"),
            "недоступен",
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
):
    spec = fake_integration_spec_factory(executor_result=exc)
    registry.register(spec)
    connection = await _make_connection(db_session, test_user.workspace_id)

    result = await dispatch_integration_tool(
        db_session,
        test_user.workspace_id,
        "yclients_book_appointment",
        {},
    )

    assert result is not None
    if expected_substring:
        assert expected_substring in result.lower()
    await db_session.refresh(connection)
    assert connection.status == expected_status
    if expects_last_error:
        assert connection.last_error is not None


async def test_resolve_respects_enabled_connection_ids_allowlist(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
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
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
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
        (IntegrationAuthError("cannot decrypt"), "переподключите"),
        (LookupError("connection vanished"), "недоступна"),
    ],
)
async def test_dispatch_load_context_errors(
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
            db_session,
            test_user.workspace_id,
            "yclients_book_appointment",
            {},
        )

    assert result is not None
    assert expected_substring in result.lower()


async def test_resolve_empty_allowlist_returns_none(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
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
