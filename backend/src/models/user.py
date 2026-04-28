from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.common import WorkspaceRoleEnum
from src.models._base import AbstractBase


class User(AbstractBase):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    test_call_number: Mapped[str | None] = mapped_column(String(20), nullable=True)

    workspace_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    workspace_role: Mapped[WorkspaceRoleEnum] = mapped_column(
        Enum(WorkspaceRoleEnum, native_enum=False),
        nullable=False,
        default=WorkspaceRoleEnum.MEMBER,
    )

    workspace: Mapped["Workspace | None"] = relationship("Workspace", back_populates="users", lazy="raise")
