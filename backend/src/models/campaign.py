from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.campaign import CampaignStatusEnum, ScheduleTypeEnum
from src.models._base import AbstractBase


class Campaign(AbstractBase):
    __tablename__ = "campaigns"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    schedule_type: Mapped[ScheduleTypeEnum] = mapped_column(
        Enum(ScheduleTypeEnum, native_enum=False, length=64),
        nullable=False,
        default=ScheduleTypeEnum.IMMEDIATE,
    )
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cron_expression: Mapped[str | None] = mapped_column(String(100), nullable=True)
    call_list: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    calling_hours: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[CampaignStatusEnum] = mapped_column(
        Enum(CampaignStatusEnum, native_enum=False, length=64),
        nullable=False,
        default=CampaignStatusEnum.DRAFT,
        index=True,
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_call_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assistant_id: Mapped[UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="campaigns", lazy="raise")
    assistant: Mapped["Assistant"] = relationship("Assistant", back_populates="campaigns", lazy="raise")
    calls: Mapped[list["Call"]] = relationship("Call", back_populates="campaign", lazy="raise")
    created_by: Mapped["User | None"] = relationship("User", lazy="raise")
