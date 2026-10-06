from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.integration import IntegrationProviderEnum, IntegrationStatusEnum
from src.integrations.base import IntegrationAuthError, IntegrationContext
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.integration import IntegrationConnection


async def load_integration_context(
    db: AsyncSession,
    workspace_id: UUID,
    connection_id: UUID,
    crypto: IntegrationCrypto | None = None,
) -> IntegrationContext:
    result = await db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.workspace_id == workspace_id,
        )
    )
    connection = result.scalar_one_or_none()
    if connection is None:
        raise LookupError(f"integration_connection {connection_id} not found in workspace {workspace_id}")

    if connection.status == IntegrationStatusEnum.NEEDS_REAUTH:
        raise IntegrationAuthError("connection_needs_reauth")
    if connection.status == IntegrationStatusEnum.DISABLED:
        raise IntegrationAuthError("connection_disabled")
    if connection.status != IntegrationStatusEnum.ACTIVE:
        raise IntegrationAuthError("connection_inactive")

    crypto_inst = crypto or get_default_crypto()
    plaintext = crypto_inst.decrypt(
        connection.encrypted_credentials,
        version=connection.encryption_key_version,
    )
    return IntegrationContext(
        workspace_id=connection.workspace_id,
        connection_id=connection.id,
        provider=IntegrationProviderEnum(connection.provider),
        display_name=connection.display_name,
        config=dict(connection.config),
        credentials=plaintext,
        direction=None,
    )
