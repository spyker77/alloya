import pytest
from fastapi import HTTPException

from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.integrations import registry
from src.integrations.base import (
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationTransientError,
)
from src.services.integration import IntegrationService


async def test_create_connection_validates_and_persists(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    # Pin the account id so we can assert the exact value flows through from
    # the validator to the persisted row.
    validator_result = ConnectResult(
        external_account_id="acct-pinned-123",
        external_account_name="Fake Account",
        config={"timezone": "Europe/Moscow"},
    )
    registry.register(fake_integration_spec_factory(validator_result=validator_result))
    service = IntegrationService(db_session)

    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="My salon",
        credentials={"user_token": "secret-token"},
    )

    assert connection.id is not None
    assert connection.workspace_id == test_user.workspace_id
    assert connection.external_account_id == "acct-pinned-123"
    assert connection.external_account_name == "Fake Account"
    assert connection.status == IntegrationStatusEnum.ACTIVE
    assert connection.encrypted_credentials != b""
    assert connection.encryption_key_version == 1
    decrypted = service.decrypt_credentials(connection)
    assert decrypted == {"user_token": "secret-token"}


@pytest.mark.parametrize(
    "validator_error,expected_status",
    [
        (IntegrationAuthError("bad token"), 401),
        (IntegrationConfigError("missing field"), 400),
        (IntegrationTransientError("boom"), 503),
    ],
)
async def test_create_connection_maps_validator_errors(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    validator_error,
    expected_status,
):
    registry.register(fake_integration_spec_factory(validator_result=validator_error))
    service = IntegrationService(db_session)
    with pytest.raises(HTTPException) as exc:
        await service.create_connection(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name="X",
            credentials={"user_token": "wrong"},
        )
    assert exc.value.status_code == expected_status


async def test_create_unknown_provider_400(db_session, test_user, integration_crypto_keys, clean_integration_registry):
    service = IntegrationService(db_session)
    with pytest.raises(HTTPException) as exc:
        await service.create_connection(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name="X",
            credentials={},
        )
    assert exc.value.status_code == 400


async def test_create_duplicate_connection_409(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="One",
        credentials={"user_token": "secret"},
    )
    with pytest.raises(HTTPException) as exc:
        await service.create_connection(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name="Two (same external account)",
            credentials={"user_token": "secret"},
        )
    assert exc.value.status_code == 409


async def test_list_connections_is_workspace_scoped(
    db_session,
    test_user,
    create_test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)

    await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="A",
        credentials={"user_token": "a"},
    )
    other = await create_test_user()
    registry._PROVIDERS.clear()
    registry._TOOL_PREFIXES.clear()
    registry.register(
        fake_integration_spec_factory(
            validator_result=ConnectResult(external_account_id="acct-other", external_account_name="Other"),
        )
    )
    await service.create_connection(
        workspace_id=other.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="B",
        credentials={"user_token": "b"},
    )

    listed = await service.list_connections(test_user.workspace_id)
    assert len(listed) == 1
    assert listed[0].display_name == "A"


async def test_get_connection_other_workspace_404(
    db_session,
    test_user,
    create_test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="A",
        credentials={"user_token": "a"},
    )
    other = await create_test_user()
    with pytest.raises(HTTPException) as exc:
        await service.get_connection(other.workspace_id, connection.id)
    assert exc.value.status_code == 404


async def test_update_display_name_only_does_not_revalidate(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="Old",
        credentials={"user_token": "secret"},
    )

    registry._PROVIDERS.clear()
    registry._TOOL_PREFIXES.clear()
    registry.register(fake_integration_spec_factory(validator_result=IntegrationAuthError("would explode")))

    updated = await service.update_connection(
        workspace_id=test_user.workspace_id,
        connection_id=connection.id,
        display_name="New",
    )
    assert updated.display_name == "New"


async def test_update_credentials_revalidates(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="X",
        credentials={"user_token": "old"},
    )
    updated = await service.update_connection(
        workspace_id=test_user.workspace_id,
        connection_id=connection.id,
        credentials={"user_token": "new"},
    )
    assert updated.status == IntegrationStatusEnum.ACTIVE
    assert service.decrypt_credentials(updated) == {"user_token": "new"}


async def test_update_credentials_rejects_account_mismatch(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="X",
        credentials={"user_token": "old"},
    )

    registry._PROVIDERS.clear()
    registry._TOOL_PREFIXES.clear()
    registry.register(
        fake_integration_spec_factory(
            validator_result=ConnectResult(external_account_id="acct-OTHER", external_account_name="Other"),
        )
    )
    with pytest.raises(HTTPException) as exc:
        await service.update_connection(
            workspace_id=test_user.workspace_id,
            connection_id=connection.id,
            credentials={"user_token": "new"},
        )
    assert exc.value.status_code == 400


async def test_delete_connection(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="X",
        credentials={"user_token": "secret"},
    )
    await service.delete_connection(workspace_id=test_user.workspace_id, connection_id=connection.id)
    listed = await service.list_connections(test_user.workspace_id)
    assert listed == []


async def test_delete_other_workspace_404(
    db_session,
    test_user,
    create_test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="X",
        credentials={"user_token": "secret"},
    )
    other = await create_test_user()
    with pytest.raises(HTTPException) as exc:
        await service.delete_connection(workspace_id=other.workspace_id, connection_id=connection.id)
    assert exc.value.status_code == 404


async def test_mark_status_persists(
    db_session, test_user, fake_integration_spec_factory, integration_crypto_keys, clean_integration_registry
):
    registry.register(fake_integration_spec_factory())
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="X",
        credentials={"user_token": "secret"},
    )
    await service.mark_status(connection, IntegrationStatusEnum.NEEDS_REAUTH, error="token expired")
    assert connection.status == IntegrationStatusEnum.NEEDS_REAUTH
    assert connection.last_error == "token expired"
