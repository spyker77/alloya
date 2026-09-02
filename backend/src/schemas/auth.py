from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from src.schemas.attribution import WorkspaceAttribution
from src.schemas.user import UserResponse
from src.security.bot_traps import BotTrapFields


class RegisterRequest(BotTrapFields):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=100)
    name: str | None = None
    invite_code: str | None = None
    referral_code: str | None = Field(None, max_length=64)
    attribution: WorkspaceAttribution | None = None
    pd_consent: bool
    marketing_consent: bool = False

    @field_validator("pd_consent")
    @classmethod
    def _require_pd_consent(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Требуется согласие на обработку персональных данных")
        return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    active_workspace_id: UUID | None
    user: UserResponse


class RefreshResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    active_workspace_id: UUID | None


class VerifyEmailRequest(BaseModel):
    token: str


class VerifyEmailPreviewResponse(BaseModel):
    email: EmailStr


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ResendVerificationResponse(BaseModel):
    message: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str


class ResetPasswordRequest(BaseModel):
    token: str
    password: str = Field(..., min_length=8, max_length=100)


class ResetPasswordResponse(BaseModel):
    message: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=8, max_length=100)


class SwitchWorkspaceRequest(BaseModel):
    workspace_id: UUID
