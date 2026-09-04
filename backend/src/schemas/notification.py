from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
    NotificationEnrollmentEnum,
)


class NotificationChannelCatalogEntry(BaseModel):
    kind: NotificationChannelKindEnum
    name_i18n_key: str
    description_i18n_key: str
    enrollment: NotificationEnrollmentEnum


class NotificationChannelCatalogResponse(BaseModel):
    items: list[NotificationChannelCatalogEntry]


class NotificationBindingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    kind: NotificationChannelKindEnum
    status: NotificationChannelStatusEnum
    destination: str
    verified_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class NotificationBindingListResponse(BaseModel):
    items: list[NotificationBindingResponse]


class PushPublicKeyResponse(BaseModel):
    public_key: str


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=255)
    auth: str = Field(min_length=1, max_length=255)


class PushSubscriptionRequest(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2048)
    keys: PushSubscriptionKeys
    expiration_time: int | None = None

    @field_validator("endpoint")
    @classmethod
    def validate_url_scheme(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("URL must use HTTPS scheme")
        return v


class PushSubscriptionRemoveRequest(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2048)


class PushSubscriptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    endpoint: str
    user_agent: str | None
    created_at: datetime
    last_used_at: datetime | None


class PushSubscriptionListResponse(BaseModel):
    items: list[PushSubscriptionResponse]


class EnrollmentStartResponse(BaseModel):
    deep_link: str
    bot_username: str
    expires_in_seconds: int
