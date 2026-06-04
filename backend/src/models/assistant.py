from uuid import UUID

from sqlalchemy import Column, Enum, ForeignKey, Index, Integer, String, Table, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.assistant import AgentRoleEnum, FirstMessageModeEnum, VadModeEnum, YandexAmpluaEnum
from src.enums.common import LanguageEnum
from src.models._base import AbstractBase, Base

assistant_knowledge_documents = Table(
    "assistant_knowledge_documents",
    Base.metadata,
    Column("assistant_id", ForeignKey("assistants.id", ondelete="CASCADE"), primary_key=True),
    Column("knowledge_document_id", ForeignKey("knowledge_documents.id", ondelete="CASCADE"), primary_key=True),
)


class Assistant(AbstractBase):
    __tablename__ = "assistants"
    __table_args__ = (Index("uq_team_entry_assistant", "team_id", unique=True, postgresql_where="is_team_entry"),)

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # S3 object key (not a URL) — render through storage.get_file_url. None → DiceBear fallback.
    avatar_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    llm_model: Mapped[str] = mapped_column(String(100), nullable=False)
    vad_mode: Mapped[VadModeEnum] = mapped_column(
        Enum(VadModeEnum, native_enum=False, length=64),
        nullable=False,
        default=VadModeEnum.MEDIUM,
    )
    silence_timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)
    max_duration_seconds: Mapped[int] = mapped_column(Integer, default=300)
    voice: Mapped[str] = mapped_column(String(100), nullable=False)
    amplua: Mapped[YandexAmpluaEnum] = mapped_column(
        Enum(YandexAmpluaEnum, native_enum=False, length=64),
        nullable=False,
        default=YandexAmpluaEnum.NEUTRAL,
    )
    language: Mapped[LanguageEnum] = mapped_column(Enum(LanguageEnum, native_enum=False, length=64), nullable=False)
    tools: Mapped[list] = mapped_column(JSONB, default=list)
    enabled_builtin_tools: Mapped[list] = mapped_column(JSONB, default=list)
    first_message_mode: Mapped[FirstMessageModeEnum] = mapped_column(
        Enum(FirstMessageModeEnum, native_enum=False, length=64),
        nullable=False,
    )
    first_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    recording_enabled: Mapped[bool] = mapped_column(nullable=False)
    recording_consent_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    role_type: Mapped[AgentRoleEnum] = mapped_column(
        Enum(AgentRoleEnum, native_enum=False, length=64),
        nullable=False,
        default=AgentRoleEnum.CUSTOM,
        index=True,
    )
    transcript_email_recipients: Mapped[list] = mapped_column(JSONB, default=list)
    forward_phone_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    auto_retry_enabled: Mapped[bool] = mapped_column(default=False)
    auto_retry_max_attempts: Mapped[int] = mapped_column(default=3)
    auto_retry_delay_minutes: Mapped[int] = mapped_column(default=60)
    self_improve_enabled: Mapped[bool] = mapped_column(default=False)
    enhanced_system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled_integration_connection_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    enabled_mcp_connection_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    vector_store_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)

    team_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("teams.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    is_team_entry: Mapped[bool] = mapped_column(default=False)
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="assistants", lazy="raise")
    calls: Mapped[list["Call"]] = relationship("Call", back_populates="assistant", lazy="raise")
    phone_numbers: Mapped[list["PhoneNumber"]] = relationship(
        "PhoneNumber",
        back_populates="assistant",
        lazy="raise",
    )
    campaigns: Mapped[list["Campaign"]] = relationship(
        "Campaign",
        back_populates="assistant",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    knowledge_documents: Mapped[list["KnowledgeDocument"]] = relationship(
        "KnowledgeDocument",
        secondary=assistant_knowledge_documents,
        back_populates="assistants",
        lazy="raise",
    )
    guidelines: Mapped[list["AssistantGuideline"]] = relationship(
        "AssistantGuideline",
        back_populates="assistant",
        cascade="save-update, merge",
        passive_deletes="all",
        order_by="AssistantGuideline.created_at",
        lazy="raise",
    )
    team: Mapped["Team | None"] = relationship("Team", back_populates="members", foreign_keys=[team_id], lazy="raise")
