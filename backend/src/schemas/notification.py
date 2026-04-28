from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.enums.notification import (
    NotificationChannelKindEnum,
    NotificationChannelStatusEnum,
)


class NotificationChannelCatalogEntry(BaseModel):
    kind: NotificationChannelKindEnum
    name_i18n_key: str
    description_i18n_key: str
    requires_enrollment: bool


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


class EnrollmentStartResponse(BaseModel):
    # After user redeems deep_link, binding flips to ACTIVE async; next bindings poll reflects it.
    deep_link: str
    bot_username: str
    expires_in_seconds: int
