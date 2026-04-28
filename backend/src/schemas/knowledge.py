from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from src.enums.knowledge import (
    KnowledgeDocumentStatusEnum,
    KnowledgeSourceTypeEnum,
    KnowledgeSyncReasonEnum,
    KnowledgeSyncStatusEnum,
)


class KnowledgeDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    original_filename: str
    content_type: str
    file_size: int
    chunk_count: int
    status: KnowledgeDocumentStatusEnum
    error_message: str | None
    source_type: KnowledgeSourceTypeEnum
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentListResponse(BaseModel):
    items: list[KnowledgeDocumentResponse]
    total: int
    page: int
    page_size: int


class KnowledgeSyncRequest(BaseModel):
    reason: KnowledgeSyncReasonEnum


class KnowledgeSyncResponse(BaseModel):
    status: KnowledgeSyncStatusEnum
    reason: KnowledgeSyncReasonEnum


class KnowledgeDocumentDownloadResponse(BaseModel):
    url: str


class KnowledgeReindexResult(BaseModel):
    status: KnowledgeSyncStatusEnum
    processed: int
    failed: int
    reason: KnowledgeSyncReasonEnum
