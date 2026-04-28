from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from src.enums.common import WorkspaceRoleEnum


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
    test_call_number: str | None = Field(None, max_length=20)


class UserResponse(UserBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str | None
    is_active: bool
    workspace_id: UUID | None
    workspace_role: WorkspaceRoleEnum
    last_login_at: datetime | None
    test_call_number: str | None
    created_at: datetime
    updated_at: datetime
