from uuid import UUID

from fastapi import APIRouter, status

from src.dependencies import McpSvc, WorkspaceAdmin, WorkspaceMember
from src.schemas.mcp import (
    McpConnectionCreateRequest,
    McpConnectionListResponse,
    McpConnectionResponse,
    McpConnectionUpdateRequest,
)

router = APIRouter(prefix="/mcp", tags=["mcp"])


@router.get("/connections")
async def list_mcp_connections(ws: WorkspaceMember, service: McpSvc) -> McpConnectionListResponse:
    """Возвращает подключённые MCP-серверы рабочего пространства. Токены не возвращаются."""
    items = await service.list_connections(ws.workspace_id)
    return McpConnectionListResponse(items=items)


@router.post("/connections", status_code=status.HTTP_201_CREATED)
async def create_mcp_connection(
    payload: McpConnectionCreateRequest,
    ws: WorkspaceAdmin,
    service: McpSvc,
) -> McpConnectionResponse:
    """Подключает MCP-сервер. Проверяет доступность сервера; токен хранится в зашифрованном виде."""
    return await service.create_connection(workspace_id=ws.workspace_id, payload=payload)


@router.patch("/connections/{connection_id}")
async def update_mcp_connection(
    connection_id: UUID,
    payload: McpConnectionUpdateRequest,
    ws: WorkspaceAdmin,
    service: McpSvc,
) -> McpConnectionResponse:
    """Изменяет подключение MCP-сервера. Пустой токен означает «оставить прежний»; смена адреса или токена проверяет доступность сервера."""
    return await service.update_connection(workspace_id=ws.workspace_id, connection_id=connection_id, payload=payload)


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_connection(connection_id: UUID, ws: WorkspaceAdmin, service: McpSvc) -> None:
    """Удаляет подключение MCP-сервера. Ассистенты больше не смогут вызывать его инструменты."""
    await service.delete_connection(workspace_id=ws.workspace_id, connection_id=connection_id)
