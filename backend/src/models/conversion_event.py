from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.conversion import ConversionGoalEnum, ConversionStatusEnum
from src.models._base import AbstractBase


class ConversionEvent(AbstractBase):
    __tablename__ = "conversion_events"
    __table_args__ = (UniqueConstraint("workspace_id", "goal", name="uq_conversion_workspace_goal"),)

    goal: Mapped[ConversionGoalEnum] = mapped_column(
        Enum(ConversionGoalEnum, native_enum=False, length=64),
        nullable=False,
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[ConversionStatusEnum] = mapped_column(
        Enum(ConversionStatusEnum, native_enum=False, length=32),
        nullable=False,
        default=ConversionStatusEnum.PENDING,
        index=True,
    )
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    price_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
