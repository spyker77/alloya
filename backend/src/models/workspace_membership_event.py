from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.common import WorkspaceRoleEnum
from src.enums.identity import WorkspaceMembershipEventTypeEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class WorkspaceMembershipEvent(AbstractBase):
    __tablename__ = "workspace_membership_events"

    event_type: Mapped[WorkspaceMembershipEventTypeEnum] = mapped_column(
        Enum(WorkspaceMembershipEventTypeEnum, native_enum=False, length=40),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    subject_user_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    actor_user_id: Mapped[UUID | None] = mapped_column(nullable=True, index=True)
    invite_id: Mapped[UUID | None] = mapped_column(nullable=True)
    previous_role: Mapped[WorkspaceRoleEnum | None] = mapped_column(
        Enum(WorkspaceRoleEnum, native_enum=False, length=64),
        nullable=True,
    )
    role: Mapped[WorkspaceRoleEnum | None] = mapped_column(
        Enum(WorkspaceRoleEnum, native_enum=False, length=64),
        nullable=True,
    )
    details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
