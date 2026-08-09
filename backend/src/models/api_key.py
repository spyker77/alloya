from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.common import WorkspaceRoleEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class APIKey(AbstractBase):
    __tablename__ = "api_keys"

    key_hash: Mapped[str] = mapped_column(String(length=64), unique=True, index=True)
    key_prefix: Mapped[str] = mapped_column(String(length=8))
    name: Mapped[str] = mapped_column(String(length=100))
    role: Mapped[WorkspaceRoleEnum] = mapped_column(
        Enum(WorkspaceRoleEnum, native_enum=False, length=32),
        nullable=False,
        server_default=WorkspaceRoleEnum.MEMBER.name,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="api_keys", lazy="raise")
