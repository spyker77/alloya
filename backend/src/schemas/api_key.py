from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums.common import WorkspaceRoleEnum


class APIKeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Human-readable name for the API key")
    expires_in_days: int | None = Field(None, ge=1, le=365, description="Number of days until expiration (optional)")
    role: WorkspaceRoleEnum = Field(
        WorkspaceRoleEnum.MEMBER,
        description="What the key may do. Never exceeds the creator's own role",
    )


class APIKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    key_prefix: str
    name: str
    role: WorkspaceRoleEnum
    is_active: bool
    expires_at: datetime | None
    last_used_at: datetime | None
    rotated_at: datetime
    created_at: datetime


class APIKeyCreatedResponse(APIKeyResponse):
    key: str = Field(..., description="The full API key - save this, it won't be shown again")


class APIKeyListResponse(BaseModel):
    items: list[APIKeyResponse]
    total: int
    page: int
    page_size: int
