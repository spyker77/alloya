from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.enums.mcp import McpAuthTypeEnum, McpTransportEnum


class McpConnectionCreateRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=255)
    server_url: str = Field(min_length=1, max_length=2048)
    transport: McpTransportEnum = McpTransportEnum.STREAMABLE_HTTP
    auth_type: McpAuthTypeEnum = McpAuthTypeEnum.BEARER
    bearer_token: str | None = Field(default=None, min_length=1)
    headers: dict[str, str] | None = None

    @field_validator("server_url")
    @classmethod
    def validate_https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("server_url must start with https://")
        return v


class McpConnectionUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    server_url: str | None = Field(default=None, min_length=1, max_length=2048)
    transport: McpTransportEnum | None = None
    auth_type: McpAuthTypeEnum | None = None
    bearer_token: str | None = Field(default=None, min_length=1)
    headers: dict[str, str] | None = None

    @field_validator("server_url")
    @classmethod
    def validate_https(cls, v: str | None) -> str | None:
        if v is not None and not v.startswith("https://"):
            raise ValueError("server_url must start with https://")
        return v


class McpConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    display_name: str
    server_url: str
    transport: McpTransportEnum
    auth_type: McpAuthTypeEnum
    created_at: datetime
    updated_at: datetime


class McpConnectionListResponse(BaseModel):
    items: list[McpConnectionResponse]
