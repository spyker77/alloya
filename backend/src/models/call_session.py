from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from src.enums.telephony import CallSessionStatusEnum, EndCallReasonEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class CallSession(AbstractBase):
    __tablename__ = "call_sessions"

    status: Mapped[CallSessionStatusEnum] = mapped_column(
        Enum(CallSessionStatusEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
        default=CallSessionStatusEnum.CONNECTING,
    )
    handler_id: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="Identifies the backend instance handling this call",
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=utcnow,
    )
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=utcnow,
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disconnect_reason: Mapped[EndCallReasonEnum | None] = mapped_column(
        Enum(EndCallReasonEnum, native_enum=False, length=64),
        nullable=True,
    )
    session_metadata: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    call_id: Mapped[UUID] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    phone_number_id: Mapped[UUID] = mapped_column(
        ForeignKey("phone_numbers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    call: Mapped["Call"] = relationship(
        "Call",
        backref=backref("session", passive_deletes=True, lazy="raise"),
        lazy="raise",
    )
    phone_number: Mapped["PhoneNumber"] = relationship(
        "PhoneNumber",
        backref=backref("sessions", passive_deletes=True, lazy="raise"),
        lazy="raise",
    )
    workspace: Mapped["Workspace"] = relationship(
        "Workspace",
        backref=backref("call_sessions", passive_deletes=True, lazy="raise"),
        lazy="raise",
    )
