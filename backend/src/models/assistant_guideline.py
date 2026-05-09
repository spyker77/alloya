from uuid import UUID

from sqlalchemy import Enum, ForeignKey, Index, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.assistant import AssistantGuidelineStatusEnum
from src.models._base import AbstractBase


class AssistantGuideline(AbstractBase):
    # Reverted rows remain for audit — operators can see what the AI tried and walked back.
    __tablename__ = "assistant_guidelines"
    __table_args__ = (Index("ix_assistant_guidelines_assistant_status", "assistant_id", "status"),)

    guideline: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    transcript_excerpt: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[AssistantGuidelineStatusEnum] = mapped_column(
        Enum(AssistantGuidelineStatusEnum, native_enum=False, length=64),
        nullable=False,
        default=AssistantGuidelineStatusEnum.ACTIVE,
        index=True,
    )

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
    source_call_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("calls.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    assistant: Mapped["Assistant"] = relationship("Assistant", back_populates="guidelines", lazy="raise")
