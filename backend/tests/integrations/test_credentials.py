from uuid import uuid4

import pytest

from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.integrations.base import IntegrationAuthError
from src.integrations.credentials import load_integration_context
from src.integrations.crypto import get_default_crypto
from src.models.integration import IntegrationConnection
from src.utils.time_utils import utcnow


async def _make_connection(
    db_session,
    workspace_id,
    status: IntegrationStatusEnum = IntegrationStatusEnum.ACTIVE,
) -> IntegrationConnection:
    # Use a unique external_account_id per invocation so parametrized tests
    # don't collide on the (workspace_id, provider, external_account_id)
    # unique constraint if the test session transaction hasn't fully rolled
    # back between cases.
    account_id = f"acct-{uuid4()}"
    crypto = get_default_crypto()
    ciphertext, version = crypto.encrypt({"user_token": "abc-123"})
    connection = IntegrationConnection(
        workspace_id=workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Cred Connection",
        external_account_id=account_id,
        external_account_name="Acct One",
        auth_type="static_token",
        encrypted_credentials=ciphertext,
        encryption_key_version=version,
        config={"timezone": "Europe/Moscow"},
        status=status,
        last_health_check_at=utcnow(),
    )
    db_session.add(connection)
    await db_session.flush()
    return connection


async def test_load_context_returns_decrypted_credentials(db_session, test_user, integration_crypto_keys):
    connection = await _make_connection(db_session, test_user.workspace_id)
    context = await load_integration_context(
        db_session,
        test_user.workspace_id,
        connection.id,
    )
    assert context.workspace_id == test_user.workspace_id
    assert context.connection_id == connection.id
    assert context.provider == IntegrationProviderEnum.YCLIENTS
    assert context.credentials == {"user_token": "abc-123"}
    assert context.config == {"timezone": "Europe/Moscow"}


async def test_load_context_raises_on_missing_connection(db_session, test_user, integration_crypto_keys):
    with pytest.raises(LookupError):
        await load_integration_context(db_session, test_user.workspace_id, uuid4())


async def test_load_context_raises_for_other_workspace(
    db_session, test_user, create_test_user, integration_crypto_keys
):
    other = await create_test_user()
    connection = await _make_connection(db_session, other.workspace_id)
    with pytest.raises(LookupError):
        await load_integration_context(db_session, test_user.workspace_id, connection.id)


@pytest.mark.parametrize(
    "status",
    [IntegrationStatusEnum.NEEDS_REAUTH, IntegrationStatusEnum.DISABLED],
)
async def test_load_context_raises_on_unusable_status(db_session, test_user, integration_crypto_keys, status):
    connection = await _make_connection(db_session, test_user.workspace_id, status=status)
    with pytest.raises(IntegrationAuthError):
        await load_integration_context(db_session, test_user.workspace_id, connection.id)
