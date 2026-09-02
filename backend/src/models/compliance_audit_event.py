from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, Integer, String
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.compliance import ComplianceAuditActionEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class ComplianceAuditEvent(AbstractBase):
    __tablename__ = "compliance_audit_events"

    action: Mapped[ComplianceAuditActionEnum] = mapped_column(
        Enum(ComplianceAuditActionEnum, native_enum=False, length=32),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    requested_by_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    subject_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    result_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    request_ip: Mapped[str | None] = mapped_column(INET, nullable=True)
    details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
