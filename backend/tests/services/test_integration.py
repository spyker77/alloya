import pytest
from fastapi import HTTPException

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.integrations import registry
from src.integrations.base import (
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationError,
    IntegrationTransientError,
    MarketplaceInstall,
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
        (IntegrationError("opaque upstream"), 502),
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


async def test_create_connection_refuses_marketplace_provider(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory(auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL))
    service = IntegrationService(db_session)
    with pytest.raises(HTTPException) as exc:
        await service.create_connection(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            display_name="X",
            credentials={},
        )
    assert exc.value.status_code == 400
    assert "marketplace" in exc.value.detail


async def test_install_from_marketplace_persists_with_encrypted_credentials(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    install = MarketplaceInstall(
        external_account_id="42",
        external_account_name="Beauty Place",
        config={"company_id": 42, "application_id": 7777, "timezone": "Europe/Moscow"},
        credentials={"user_token": "system-user-tkn"},
    )
    registry.register(
        fake_integration_spec_factory(
            auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
            marketplace_install_result=install,
        )
    )
    service = IntegrationService(db_session)
    connection = await service.install_from_marketplace(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        query_params={"salon_id": "42"},
    )
    assert connection.external_account_id == "42"
    assert connection.external_account_name == "Beauty Place"
    assert connection.auth_type == IntegrationAuthTypeEnum.MARKETPLACE_INSTALL
    assert connection.config == {"company_id": 42, "application_id": 7777, "timezone": "Europe/Moscow"}
    assert connection.status == IntegrationStatusEnum.ACTIVE
    decrypted = service.decrypt_credentials(connection)
    assert decrypted == {"user_token": "system-user-tkn"}


async def test_install_from_marketplace_is_idempotent(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    # Same salon reinstalling must upsert (not 409). Walk a 2-step result iterator
    # since registry.register() is idempotent — can't swap specs mid-test.
    results = iter(
        [
            MarketplaceInstall(
                external_account_id="42",
                external_account_name="Beauty Place v1",
                config={"company_id": 42, "application_id": 7777},
                credentials={"user_token": "old-token"},
            ),
            MarketplaceInstall(
                external_account_id="42",
                external_account_name="Beauty Place v2",
                config={"company_id": 42, "application_id": 7777, "timezone": "Europe/Moscow"},
                credentials={"user_token": "new-token"},
            ),
        ]
    )

    spec = fake_integration_spec_factory(auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL)
    object.__setattr__(spec, "marketplace_installer", lambda _q: _async_next(results))
    registry.register(spec)

    service = IntegrationService(db_session)
    a = await service.install_from_marketplace(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        query_params={"salon_id": "42"},
    )
    b = await service.install_from_marketplace(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        query_params={"salon_id": "42"},
    )
    assert a.id == b.id
    assert b.external_account_name == "Beauty Place v2"
    assert b.config["timezone"] == "Europe/Moscow"
    decrypted = service.decrypt_credentials(b)
    assert decrypted == {"user_token": "new-token"}


async def _async_next(it):
    return next(it)


async def test_install_from_marketplace_refuses_non_marketplace_provider(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    registry.register(fake_integration_spec_factory())  # default = STATIC_TOKEN
    service = IntegrationService(db_session)
    with pytest.raises(HTTPException) as exc:
        await service.install_from_marketplace(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            query_params={"salon_id": "42"},
        )
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "installer_error,expected_status",
    [
        (IntegrationAuthError("partner token rejected"), 401),
        (IntegrationConfigError("salon_id missing"), 400),
        (IntegrationTransientError("upstream slow"), 503),
        (IntegrationError("opaque marketplace error"), 502),
    ],
)
async def test_install_from_marketplace_maps_installer_errors(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
    installer_error,
    expected_status,
):
    registry.register(
        fake_integration_spec_factory(
            auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
            marketplace_install_result=installer_error,
        )
    )
    service = IntegrationService(db_session)
    with pytest.raises(HTTPException) as exc:
        await service.install_from_marketplace(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            query_params={"salon_id": "42"},
        )
    assert exc.value.status_code == expected_status


async def test_delete_connection_runs_marketplace_uninstaller(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    install = MarketplaceInstall(
        external_account_id="42",
        external_account_name="Beauty Place",
        config={"company_id": 42, "application_id": 7777},
        credentials={"user_token": "tkn"},
    )
    spec = fake_integration_spec_factory(
        auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
        marketplace_install_result=install,
    )
    called_with: list = []

    async def _record(ctx):
        called_with.append((ctx.workspace_id, dict(ctx.config), dict(ctx.credentials)))

    object.__setattr__(spec, "marketplace_uninstaller", _record)
    registry.register(spec)
    service = IntegrationService(db_session)
    connection = await service.install_from_marketplace(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        query_params={"salon_id": "42"},
    )

    await service.delete_connection(workspace_id=test_user.workspace_id, connection_id=connection.id)

    assert len(called_with) == 1
    workspace_id_arg, config_arg, creds_arg = called_with[0]
    assert workspace_id_arg == test_user.workspace_id
    assert config_arg["company_id"] == 42
    assert creds_arg == {"user_token": "tkn"}


async def test_delete_connection_skips_uninstaller_for_form_input_provider(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    # Form-input providers don't carry a marketplace_uninstaller — delete must
    # short-circuit the uninstall branch entirely.
    registry.register(fake_integration_spec_factory())  # default = STATIC_TOKEN, no uninstaller
    service = IntegrationService(db_session)
    connection = await service.create_connection(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        display_name="X",
        credentials={"user_token": "secret"},
    )
    # Should run cleanly without calling any external hook.
    await service.delete_connection(workspace_id=test_user.workspace_id, connection_id=connection.id)


async def test_delete_connection_swallows_uninstaller_errors(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    # If the marketplace_uninstaller raises (e.g. provider's API is down), we
    # MUST still delete the local row — leaving stale records would block reinstalls.
    install = MarketplaceInstall(
        external_account_id="42",
        external_account_name="Beauty Place",
        config={"company_id": 42, "application_id": 7777},
        credentials={"user_token": "tkn"},
    )
    spec = fake_integration_spec_factory(
        auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL,
        marketplace_install_result=install,
    )

    async def _explode(_ctx):
        raise RuntimeError("provider API down")

    object.__setattr__(spec, "marketplace_uninstaller", _explode)
    registry.register(spec)

    service = IntegrationService(db_session)
    connection = await service.install_from_marketplace(
        workspace_id=test_user.workspace_id,
        provider=IntegrationProviderEnum.YCLIENTS,
        query_params={"salon_id": "42"},
    )
    # Should NOT raise.
    await service.delete_connection(workspace_id=test_user.workspace_id, connection_id=connection.id)
    # Verify the row was actually deleted despite the uninstaller error.
    with pytest.raises(HTTPException) as exc:
        await service.get_connection(test_user.workspace_id, connection.id)
    assert exc.value.status_code == 404


async def test_install_from_marketplace_500_when_installer_not_configured(
    db_session,
    test_user,
    fake_integration_spec_factory,
    integration_crypto_keys,
    clean_integration_registry,
):
    # Provider declares MARKETPLACE_INSTALL auth but forgot to register an installer.
    spec = fake_integration_spec_factory(auth_type=IntegrationAuthTypeEnum.MARKETPLACE_INSTALL)
    # Don't pass marketplace_install_result — installer stays None.
    registry.register(spec)

    service = IntegrationService(db_session)
    with pytest.raises(HTTPException) as exc:
        await service.install_from_marketplace(
            workspace_id=test_user.workspace_id,
            provider=IntegrationProviderEnum.YCLIENTS,
            query_params={"salon_id": "42"},
        )
    assert exc.value.status_code == 500
    assert "installer_not_configured" in exc.value.detail
