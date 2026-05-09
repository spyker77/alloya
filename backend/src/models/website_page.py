from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.knowledge import KnowledgeDocumentStatusEnum
from src.models._base import AbstractBase


class WebsitePage(AbstractBase):
    __tablename__ = "website_pages"

    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    path: Mapped[str] = mapped_column(String(2000), nullable=False)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[KnowledgeDocumentStatusEnum] = mapped_column(
        Enum(KnowledgeDocumentStatusEnum, native_enum=False, length=64),
        default=KnowledgeDocumentStatusEnum.PROCESSING,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    word_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    website_source_id: Mapped[UUID] = mapped_column(
        ForeignKey("website_sources.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    knowledge_document_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    website_source: Mapped["WebsiteSource"] = relationship("WebsiteSource", back_populates="pages", lazy="raise")
    knowledge_document: Mapped["KnowledgeDocument | None"] = relationship("KnowledgeDocument", lazy="raise")
