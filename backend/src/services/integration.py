import logging
from typing import Any
from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.infrastructure.db import get_db
from src.integrations import registry
from src.integrations.base import (
    ConnectResult,
    IntegrationAuthError,
    IntegrationConfigError,
    IntegrationContext,
    IntegrationError,
    IntegrationTransientError,
    MarketplaceInstall,
    ProviderSpec,
)
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.integration import IntegrationConnection
from src.services.integration_state import set_connection_status
from src.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


class IntegrationService:
    def __init__(self, db: AsyncSession, crypto: IntegrationCrypto | None = None) -> None:
        self.db = db
        # Lazy-resolve singleton so import-time has no key dependency; tests can inject crypto.
        self._crypto_override = crypto

    @property
    def crypto(self) -> IntegrationCrypto:
        return self._crypto_override or get_default_crypto()

    async def list_connections(self, workspace_id: UUID) -> list[IntegrationConnection]:
        result = await self.db.execute(
            select(IntegrationConnection)
            .where(IntegrationConnection.workspace_id == workspace_id)
            .order_by(IntegrationConnection.provider, IntegrationConnection.display_name)
        )
        return list(result.scalars().all())

    async def get_connection(self, workspace_id: UUID, connection_id: UUID) -> IntegrationConnection:
        result = await self.db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == connection_id,
                IntegrationConnection.workspace_id == workspace_id,
            )
        )
        connection = result.scalar_one_or_none()
        if connection is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="integration_not_found")
        return connection

    def decrypt_credentials(self, connection: IntegrationConnection) -> dict[str, Any]:
        return self.crypto.decrypt(connection.encrypted_credentials, version=connection.encryption_key_version)

    async def create_connection(
        self,
        workspace_id: UUID,
        provider: IntegrationProviderEnum,
        display_name: str,
        credentials: dict[str, Any],
    ) -> IntegrationConnection:
        spec = self._require_ready_spec(provider)
        if spec.auth_method.type == IntegrationAuthTypeEnum.MARKETPLACE_INSTALL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="provider_uses_marketplace_install",
            )
        connect_result = await self._probe(spec, credentials)

        ciphertext, version = self.crypto.encrypt(credentials)

        # ON CONFLICT DO NOTHING avoids the ERROR-log noise of catching IntegrityError.
        stmt = (
            pg_insert(IntegrationConnection)
            .values(
                workspace_id=workspace_id,
                provider=provider,
                display_name=display_name,
                external_account_id=connect_result.external_account_id,
                external_account_name=connect_result.external_account_name,
                auth_type=spec.auth_method.type,
                encrypted_credentials=ciphertext,
                encryption_key_version=version,
                config=dict(connect_result.config),
                status=IntegrationStatusEnum.ACTIVE,
                last_health_check_at=utcnow(),
            )
            .on_conflict_do_nothing(
                index_elements=["workspace_id", "provider", "external_account_id"],
            )
            .returning(IntegrationConnection.id)
        )
        result = await self.db.execute(stmt)
        new_id = result.scalar_one_or_none()
        if new_id is None:
            # Constraint hit — customer is connecting the same external account twice.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Интеграция уже подключена",
            )
        await self.db.commit()
        connection = (
            await self.db.execute(select(IntegrationConnection).where(IntegrationConnection.id == new_id))
        ).scalar_one()
        return connection

    async def update_connection(
        self,
        workspace_id: UUID,
        connection_id: UUID,
        display_name: str | None = None,
        credentials: dict[str, Any] | None = None,
    ) -> IntegrationConnection:
        connection = await self.get_connection(workspace_id, connection_id)

        if display_name is not None:
            connection.display_name = display_name

        if credentials is not None:
            spec = self._require_spec(connection.provider)
            connect_result = await self._probe(spec, credentials)
            # Refuse silent account swaps so the uniqueness constraint stays sane.
            if connect_result.external_account_id != connection.external_account_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="integration_account_mismatch",
                )
            ciphertext, version = self.crypto.encrypt(credentials)
            connection.encrypted_credentials = ciphertext
            connection.encryption_key_version = version
            connection.config = dict(connect_result.config)
            set_connection_status(connection, IntegrationStatusEnum.ACTIVE, "подключение восстановлено")
            connection.last_error = None
            connection.last_health_check_at = utcnow()
            if connect_result.external_account_name is not None:
                connection.external_account_name = connect_result.external_account_name

        await self.db.commit()
        await self.db.refresh(connection)
        return connection

    async def install_from_marketplace(
        self,
        workspace_id: UUID,
        provider: IntegrationProviderEnum,
        query_params: dict[str, Any],
    ) -> IntegrationConnection:
        spec = self._require_ready_spec(provider)
        if spec.auth_method.type != IntegrationAuthTypeEnum.MARKETPLACE_INSTALL:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="provider_does_not_support_marketplace_install",
            )
        if spec.marketplace_installer is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="marketplace_installer_not_configured",
            )

        try:
            install: MarketplaceInstall = await spec.marketplace_installer(query_params)
        except IntegrationConfigError as exc:
            logger.info(f"Marketplace installation configuration rejected: {exc}")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="integration_config_invalid",
            ) from exc
        except IntegrationAuthError as exc:
            logger.info(f"Marketplace installation authentication failed: {exc}")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="integration_auth_failed",
            ) from exc
        except IntegrationTransientError as exc:
            logger.warning(f"Marketplace installation failed transiently: {exc}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="integration_transient",
            ) from exc
        except IntegrationError as exc:
            logger.warning(f"Marketplace installation failed: {exc}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="integration_error",
            ) from exc

        ciphertext, version = self.crypto.encrypt(install.credentials)
        display_name = install.external_account_name or f"{provider.value}:{install.external_account_id}"

        # Reinstall = upsert (refresh creds in place, no 409).
        stmt = (
            pg_insert(IntegrationConnection)
            .values(
                workspace_id=workspace_id,
                provider=provider,
                display_name=display_name,
                external_account_id=install.external_account_id,
                external_account_name=install.external_account_name,
                auth_type=spec.auth_method.type,
                encrypted_credentials=ciphertext,
                encryption_key_version=version,
                config=dict(install.config),
                status=IntegrationStatusEnum.ACTIVE,
                last_health_check_at=utcnow(),
            )
            .on_conflict_do_update(
                index_elements=["workspace_id", "provider", "external_account_id"],
                set_={
                    "external_account_name": install.external_account_name,
                    "encrypted_credentials": ciphertext,
                    "encryption_key_version": version,
                    "config": dict(install.config),
                    "last_error": None,
                    "last_health_check_at": utcnow(),
                },
            )
            .returning(IntegrationConnection.id)
        )
        result = await self.db.execute(stmt)
        new_id = result.scalar_one()
        await self.db.commit()
        # populate_existing bypasses the identity-map cache for reinstalls.
        connection = (
            await self.db.execute(
                select(IntegrationConnection)
                .where(IntegrationConnection.id == new_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if set_connection_status(connection, IntegrationStatusEnum.ACTIVE, "переустановка из маркетплейса"):
            await self.db.commit()
        return connection

    async def delete_connection(self, workspace_id: UUID, connection_id: UUID) -> None:
        connection = await self.get_connection(workspace_id, connection_id)

        spec = registry.get_or_none(connection.provider)
        if spec and spec.marketplace_uninstaller:
            try:
                plaintext = self.decrypt_credentials(connection)
            except Exception:
                plaintext = {}
            context = IntegrationContext(
                workspace_id=connection.workspace_id,
                connection_id=connection.id,
                provider=connection.provider,
                display_name=connection.display_name,
                config=dict(connection.config),
                credentials=plaintext,
            )
            try:
                await spec.marketplace_uninstaller(context)
            except Exception:
                logger.exception(
                    f"marketplace_uninstall_failed: provider={connection.provider.value} connection={connection.id}"
                )

        await self.db.delete(connection)
        await self.db.commit()

    def _require_ready_spec(self, provider: IntegrationProviderEnum) -> ProviderSpec:
        spec = self._require_spec(provider)
        if not spec.ready:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"provider_not_available:{provider.value}",
            )
        return spec

    def _require_spec(self, provider: IntegrationProviderEnum) -> ProviderSpec:
        spec = registry.get_or_none(provider)
        if spec is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unknown_provider:{provider.value}",
            )
        return spec

    async def _probe(self, spec: ProviderSpec, credentials: dict[str, Any]) -> ConnectResult:
        try:
            return await spec.validator(credentials)
        except IntegrationAuthError as exc:
            logger.info(f"Integration authentication probe failed: {exc}")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="integration_auth_failed",
            ) from exc
        except IntegrationConfigError as exc:
            logger.info(f"Integration configuration probe failed: {exc}")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="integration_config_invalid",
            ) from exc
        except IntegrationTransientError as exc:
            logger.warning(f"Integration probe failed transiently: {exc}")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="integration_transient",
            ) from exc
        except IntegrationError as exc:
            logger.warning(f"Integration probe failed: {exc}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="integration_error",
            ) from exc


async def get_integration_service(db: AsyncSession = Depends(get_db)) -> IntegrationService:
    return IntegrationService(db)
