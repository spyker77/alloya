from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.enums.webhook import WebhookDeliveryStatusEnum, WebhookEndpointStatusEnum, WebhookEventTypeEnum


class WebhookEndpointCreateRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    description: str | None = Field(None, max_length=255)
    event_types: list[WebhookEventTypeEnum] | None = None

    @field_validator("url")
    @classmethod
    def validate_https(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("url must start with https://")
        return v

    @field_validator("event_types")
    @classmethod
    def validate_event_types(cls, v: list[WebhookEventTypeEnum] | None) -> list[WebhookEventTypeEnum] | None:
        if v is not None and not v:
            raise ValueError("event_types must name at least one event, or be omitted for all events")
        return v


class WebhookEndpointStatusRequest(BaseModel):
    status: WebhookEndpointStatusEnum


class WebhookEndpointEventsRequest(BaseModel):
    event_types: list[WebhookEventTypeEnum] | None = None

    @field_validator("event_types")
    @classmethod
    def validate_event_types(cls, v: list[WebhookEventTypeEnum] | None) -> list[WebhookEventTypeEnum] | None:
        if v is not None and not v:
            raise ValueError("event_types must name at least one event, or be omitted for all events")
        return v


class WebhookEndpointResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    description: str | None
    status: WebhookEndpointStatusEnum
    event_types: list[WebhookEventTypeEnum] | None
    consecutive_failures: int
    created_at: datetime


class WebhookEndpointCreatedResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    endpoint: WebhookEndpointResponse
    secret: str


class WebhookEndpointListResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    items: list[WebhookEndpointResponse]


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_id: UUID
    status: WebhookDeliveryStatusEnum
    attempts: int
    last_status_code: int | None
    last_error: str | None
    delivered_at: datetime | None
    next_attempt_at: datetime | None
    created_at: datetime


class WebhookDeliveryListResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    items: list[WebhookDeliveryResponse]


class WebhookEventCatalogResponse(BaseModel):
    items: list[WebhookEventTypeEnum]
