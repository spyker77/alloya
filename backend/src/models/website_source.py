from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.knowledge import WebsiteSourceStatusEnum
from src.models._base import AbstractBase


class WebsiteSource(AbstractBase):
    __tablename__ = "website_sources"

    url: Mapped[str] = mapped_column(String(500), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    max_depth: Mapped[int] = mapped_column(Integer, default=3)
    max_pages: Mapped[int] = mapped_column(Integer, default=100)
    status: Mapped[WebsiteSourceStatusEnum] = mapped_column(
        Enum(WebsiteSourceStatusEnum, native_enum=False, length=64),
        default=WebsiteSourceStatusEnum.IDLE,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    cron_expression: Mapped[str | None] = mapped_column(String(100), nullable=True)
    include_paths: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    exclude_paths: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    external_crawl_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    crawl_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="website_sources", lazy="raise")
    pages: Mapped[list["WebsitePage"]] = relationship(
        "WebsitePage",
        back_populates="website_source",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
