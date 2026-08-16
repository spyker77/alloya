from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums.integration import (
    IntegrationAuthFieldKindEnum,
    IntegrationAuthTypeEnum,
    IntegrationProviderEnum,
    IntegrationStatusEnum,
)


class IntegrationAuthFieldSchema(BaseModel):
    key: str
    label_i18n_key: str
    kind: IntegrationAuthFieldKindEnum
    placeholder: str
    help_i18n_key: str | None
    required: bool


class IntegrationAuthMethodSchema(BaseModel):
    type: IntegrationAuthTypeEnum
    fields: list[IntegrationAuthFieldSchema]


class IntegrationToolSchema(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


class IntegrationProviderSchema(BaseModel):
    provider: IntegrationProviderEnum
    name_i18n_key: str
    description_i18n_key: str
    auth_method: IntegrationAuthMethodSchema
    tool_prefix: str
    tools: list[IntegrationToolSchema]
    ready: bool
    marketplace_listing_url: str | None = None


class IntegrationProviderListResponse(BaseModel):
    items: list[IntegrationProviderSchema]


class IntegrationConnectionCreateRequest(BaseModel):
    provider: IntegrationProviderEnum
    display_name: str = Field(min_length=1, max_length=255)
    credentials: dict[str, Any]


class IntegrationConnectionUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=255)
    credentials: dict[str, Any] | None = None


class IntegrationConnectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    workspace_id: UUID
    provider: IntegrationProviderEnum
    display_name: str
    external_account_id: str
    external_account_name: str | None
    auth_type: IntegrationAuthTypeEnum
    config: dict[str, Any]
    status: IntegrationStatusEnum
    last_error: str | None
    last_health_check_at: datetime | None
    created_at: datetime
    updated_at: datetime


class IntegrationConnectionListResponse(BaseModel):
    items: list[IntegrationConnectionResponse]
