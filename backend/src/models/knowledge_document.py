from uuid import UUID

from sqlalchemy import Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.knowledge import KnowledgeDocumentStatusEnum, KnowledgeSourceTypeEnum
from src.models._base import AbstractBase


class KnowledgeDocument(AbstractBase):
    __tablename__ = "knowledge_documents"

    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[KnowledgeDocumentStatusEnum] = mapped_column(
        Enum(KnowledgeDocumentStatusEnum, native_enum=False, length=64),
        default=KnowledgeDocumentStatusEnum.PROCESSING,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_type: Mapped[KnowledgeSourceTypeEnum] = mapped_column(
        Enum(KnowledgeSourceTypeEnum, native_enum=False, length=64),
        default=KnowledgeSourceTypeEnum.UPLOAD,
    )
    vector_store_file_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="knowledge_documents", lazy="raise")
    assistants: Mapped[list["Assistant"]] = relationship(
        "Assistant",
        secondary="assistant_knowledge_documents",
        back_populates="knowledge_documents",
        lazy="raise",
    )
