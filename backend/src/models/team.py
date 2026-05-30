from uuid import UUID

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.models._base import AbstractBase


class Team(AbstractBase):
    __tablename__ = "teams"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    entry_assistant_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("assistants.id", ondelete="SET NULL"), nullable=True
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="teams", lazy="raise")
    members: Mapped[list["Assistant"]] = relationship(
        "Assistant",
        back_populates="team",
        foreign_keys="Assistant.team_id",
        lazy="raise",
        passive_deletes=True,
    )
