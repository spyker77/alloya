import logging
from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.infrastructure.db import get_db
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.mcp import McpConnection
from src.schemas.mcp import McpConnectionCreateRequest
from src.services.mcp_client import McpClientError, McpClientService, McpUrlNotAllowedError, get_mcp_client_service

logger = logging.getLogger(__name__)


class McpService:
    def __init__(
        self,
        db: AsyncSession,
        crypto: IntegrationCrypto | None = None,
        client: McpClientService | None = None,
    ) -> None:
        self.db = db
        self._crypto_override = crypto
        self.client = client or get_mcp_client_service()

    @property
    def crypto(self) -> IntegrationCrypto:
        return self._crypto_override or get_default_crypto()

    async def list_connections(self, workspace_id: UUID) -> list[McpConnection]:
        result = await self.db.execute(
            select(McpConnection).where(McpConnection.workspace_id == workspace_id).order_by(McpConnection.display_name)
        )
        return list(result.scalars().all())

    async def get_connection(self, workspace_id: UUID, connection_id: UUID) -> McpConnection:
        result = await self.db.execute(
            select(McpConnection).where(
                McpConnection.id == connection_id,
                McpConnection.workspace_id == workspace_id,
            )
        )
        connection = result.scalar_one_or_none()
        if connection is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="mcp_connection_not_found")
        return connection

    def decrypt_token(self, connection: McpConnection) -> str:
        return self.crypto.decrypt_string(connection.encrypted_credentials, version=connection.encryption_key_version)

    async def create_connection(self, workspace_id: UUID, payload: McpConnectionCreateRequest) -> McpConnection:
        await self._validate(payload.transport, payload.server_url, payload.bearer_token)

        ciphertext, key_version = self.crypto.encrypt_string(payload.bearer_token)
        connection = McpConnection(
            workspace_id=workspace_id,
            display_name=payload.display_name,
            server_url=payload.server_url,
            transport=payload.transport,
            auth_type=McpAuthTypeEnum.BEARER,
            encrypted_credentials=ciphertext,
            encryption_key_version=key_version,
        )
        self.db.add(connection)
        try:
            await self.db.commit()
        except IntegrityError as e:
            await self.db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="mcp_connection_already_exists") from e
        await self.db.refresh(connection)
        return connection

    async def delete_connection(self, workspace_id: UUID, connection_id: UUID) -> None:
        connection = await self.get_connection(workspace_id, connection_id)
        await self.db.delete(connection)
        await self.db.commit()

    async def _validate(self, transport: McpTransportEnum, server_url: str, token: str) -> None:
        try:
            await self.client.discover_tools(server_url, transport, token)
        except McpUrlNotAllowedError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"mcp_url_not_allowed:{e}") from e
        except McpClientError as e:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"mcp_connect_failed:{e}") from e


async def get_mcp_service(db: AsyncSession = Depends(get_db)) -> McpService:
    return McpService(db)
