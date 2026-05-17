from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from src.enums.common import WorkspaceRoleEnum
from src.schemas.workspace import WorkspaceSummary


class UserBase(BaseModel):
    email: EmailStr


class UserCreate(UserBase):
    password: str = Field(..., min_length=8, max_length=100)
    name: str | None = None


class UserUpdate(BaseModel):
    email: EmailStr | None = None
    name: str | None = None
    password: str | None = Field(None, min_length=8, max_length=100)
    is_active: bool | None = None


class MembershipResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    workspace: WorkspaceSummary
    role: WorkspaceRoleEnum
    joined_at: datetime


class UserResponse(UserBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str | None
    is_active: bool
    memberships: list[MembershipResponse]
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
