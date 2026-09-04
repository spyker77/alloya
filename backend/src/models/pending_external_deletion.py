from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.compliance import ExternalObjectKindEnum
from src.models._base import AbstractBase


class PendingExternalDeletion(AbstractBase):
    __tablename__ = "pending_external_deletions"
    __table_args__ = (UniqueConstraint("kind", "reference", name="uq_pending_external_deletions_kind_reference"),)

    kind: Mapped[ExternalObjectKindEnum] = mapped_column(
        Enum(ExternalObjectKindEnum, native_enum=False, length=32),
        nullable=False,
    )
    reference: Mapped[str] = mapped_column(String(512), nullable=False)
    workspace_id: Mapped[UUID | None] = mapped_column(nullable=True, index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
