import logging
import re
from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum
from src.infrastructure.db import get_db
from src.integrations.crypto import IntegrationCrypto, get_default_crypto
from src.models.mcp import McpConnection
from src.schemas.mcp import McpConnectionCreateRequest, McpConnectionUpdateRequest
from src.services.mcp_client import McpClientError, McpClientService, McpUrlNotAllowedError, get_mcp_client_service

logger = logging.getLogger(__name__)

MAX_CUSTOM_HEADERS = 8
MAX_HEADER_NAME_LEN = 64
MAX_HEADER_VALUE_LEN = 4096
RESERVED_HEADER_NAMES = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "connection",
        "transfer-encoding",
        "accept",
        "upgrade",
    }
)
HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")


def connection_auth_headers(connection: McpConnection, crypto: IntegrationCrypto) -> dict[str, str]:
    if connection.auth_type == McpAuthTypeEnum.NONE:
        return {}
    stored = crypto.decrypt(connection.encrypted_credentials, version=connection.encryption_key_version)
    headers = stored.get("headers")
    return {str(name): str(value) for name, value in headers.items()} if isinstance(headers, dict) else {}


def validate_custom_headers(headers: dict[str, str]) -> dict[str, str]:
    if not headers:
        raise ValueError("at least one header is required")
    if len(headers) > MAX_CUSTOM_HEADERS:
        raise ValueError(f"at most {MAX_CUSTOM_HEADERS} headers are allowed")
    cleaned: dict[str, str] = {}
    for raw_name, raw_value in headers.items():
        name = str(raw_name).strip()
        value = str(raw_value)
        if not HEADER_NAME_RE.match(name) or len(name) > MAX_HEADER_NAME_LEN:
            raise ValueError(f"invalid header name: {name!r}")
        if name.lower() in RESERVED_HEADER_NAMES:
            raise ValueError(f"header {name} is set by the transport and cannot be overridden")
        if not value or len(value) > MAX_HEADER_VALUE_LEN:
            raise ValueError(f"header {name} needs a value of 1..{MAX_HEADER_VALUE_LEN} characters")
        if any(ch in value for ch in ("\r", "\n", "\0")):
            raise ValueError(f"header {name} must not contain control characters")
        cleaned[name] = value
    return cleaned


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

    def auth_headers(self, connection: McpConnection) -> dict[str, str]:
        return connection_auth_headers(connection, self.crypto)

    async def create_connection(self, workspace_id: UUID, payload: McpConnectionCreateRequest) -> McpConnection:
        headers = self._headers_for(payload)
        await self._validate(payload.transport, payload.server_url, headers)

        ciphertext, key_version = self.crypto.encrypt({"headers": headers})
        connection = McpConnection(
            workspace_id=workspace_id,
            display_name=payload.display_name,
            server_url=payload.server_url,
            transport=payload.transport,
            auth_type=payload.auth_type,
            encrypted_credentials=ciphertext,
            encryption_key_version=key_version,
        )
        self.db.add(connection)
        try:
            await self.db.commit()
        except IntegrityError as e:
            await self.db.rollback()
            if "uq_mcp_connections_workspace_url" not in str(e.orig):
                raise
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="mcp_connection_already_exists") from e
        await self.db.refresh(connection)
        return connection

    async def update_connection(
        self,
        workspace_id: UUID,
        connection_id: UUID,
        payload: McpConnectionUpdateRequest,
    ) -> McpConnection:
        connection = await self.get_connection(workspace_id, connection_id)

        server_url = payload.server_url or connection.server_url
        transport = payload.transport or connection.transport
        auth_type = payload.auth_type or connection.auth_type
        credentials_given = payload.bearer_token is not None or payload.headers is not None
        dropping_credentials = auth_type == McpAuthTypeEnum.NONE
        switching_type = payload.auth_type is not None and payload.auth_type != connection.auth_type

        if switching_type and not credentials_given and not dropping_credentials:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mcp_credentials_required")

        if dropping_credentials:
            headers = {}
        elif credentials_given:
            probe = McpConnectionCreateRequest.model_construct(
                auth_type=auth_type,
                bearer_token=payload.bearer_token,
                headers=payload.headers,
            )
            headers = self._headers_for(probe)
        else:
            headers = self.auth_headers(connection)

        reaches_differently = (
            server_url != connection.server_url
            or transport != connection.transport
            or credentials_given
            or (switching_type and dropping_credentials)
        )
        if reaches_differently:
            await self._validate(transport, server_url, headers)

        connection.display_name = payload.display_name or connection.display_name
        connection.server_url = server_url
        connection.transport = transport
        connection.auth_type = auth_type
        if dropping_credentials or credentials_given:
            ciphertext, key_version = self.crypto.encrypt({"headers": headers})
            connection.encrypted_credentials = ciphertext
            connection.encryption_key_version = key_version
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

    @staticmethod
    def _headers_for(payload: McpConnectionCreateRequest) -> dict[str, str]:
        if payload.auth_type == McpAuthTypeEnum.BEARER:
            if not payload.bearer_token:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mcp_bearer_token_required")
            return {"Authorization": f"Bearer {payload.bearer_token}"}
        if payload.auth_type == McpAuthTypeEnum.CUSTOM_HEADERS:
            try:
                return validate_custom_headers(payload.headers or {})
            except ValueError as exc:
                logger.info(f"Rejected MCP custom headers: {exc}")
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mcp_invalid_header") from exc
        if payload.auth_type == McpAuthTypeEnum.NONE:
            return {}
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mcp_auth_type_unsupported")

    async def _validate(self, transport: McpTransportEnum, server_url: str, headers: dict[str, str]) -> None:
        try:
            await self.client.discover_tools(server_url, transport, headers)
        except McpUrlNotAllowedError as exc:
            logger.info(f"Rejected MCP server URL: {exc}")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="mcp_url_not_allowed") from exc
        except McpClientError as exc:
            logger.warning(f"MCP connection probe failed: {exc}")
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="mcp_connect_failed") from exc


async def get_mcp_service(db: AsyncSession = Depends(get_db)) -> McpService:
    return McpService(db)
