from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from src.enums.knowledge import KnowledgeDocumentStatusEnum, WebsiteSourceStatusEnum
from src.utils.cron_utils import CronExpression


def _empty_to_none(v: str | list | None) -> str | list | None:
    if v == "" or v == []:
        return None
    return v


class WebsiteSourceCreate(BaseModel):
    url: HttpUrl
    name: str | None = None
    max_depth: int = Field(default=3, ge=1, le=5)
    max_pages: int = Field(default=100, ge=10, le=300)
    cron_expression: CronExpression = None
    include_paths: list[str] | None = None
    exclude_paths: list[str] | None = None

    @field_validator("cron_expression", "include_paths", "exclude_paths", mode="before")
    @classmethod
    def normalize_empty(cls, v: str | list | None) -> str | list | None:
        return _empty_to_none(v)


class WebsiteSourceUpdate(BaseModel):
    name: str | None = None
    max_depth: int | None = Field(default=None, ge=1, le=5)
    max_pages: int | None = Field(default=None, ge=10, le=300)
    cron_expression: CronExpression = None
    include_paths: list[str] | None = None
    exclude_paths: list[str] | None = None

    @field_validator("cron_expression", "include_paths", "exclude_paths", mode="before")
    @classmethod
    def normalize_empty(cls, v: str | list | None) -> str | list | None:
        return _empty_to_none(v)


class WebsiteSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    name: str
    max_depth: int
    max_pages: int
    status: WebsiteSourceStatusEnum
    error_message: str | None
    last_crawled_at: datetime | None
    page_count: int
    cron_expression: str | None
    include_paths: list[str] | None
    exclude_paths: list[str] | None
    created_at: datetime
    updated_at: datetime


class WebsiteSourceListResponse(BaseModel):
    items: list[WebsiteSourceResponse]
    total: int
    page: int
    page_size: int


class WebsitePageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    path: str
    title: str | None
    is_locked: bool
    status: KnowledgeDocumentStatusEnum
    error_message: str | None
    word_count: int | None
    last_crawled_at: datetime | None
    knowledge_document_id: UUID | None
    created_at: datetime
    updated_at: datetime


class WebsitePageDetailResponse(WebsitePageResponse):
    content: str | None = None


class WebsitePageUpdate(BaseModel):
    content: str | None = None
    is_locked: bool | None = None


class WebsitePageListResponse(BaseModel):
    items: list[WebsitePageResponse]
    total: int
    page: int
    page_size: int


class LinkAssistantRequest(BaseModel):
    assistant_id: UUID


class LinkAssistantResponse(BaseModel):
    linked: int
