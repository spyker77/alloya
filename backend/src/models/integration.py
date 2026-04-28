from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.integration import IntegrationAuthTypeEnum, IntegrationProviderEnum, IntegrationStatusEnum
from src.models._base import AbstractBase


class IntegrationConnection(AbstractBase):
    # Credentials are MultiFernet ciphertext; encryption_key_version tracks the sealing key
    # so we can rotate keys without immediate re-encryption.
    # (workspace_id, provider, external_account_id) unique — same external account can't connect twice.
    __tablename__ = "integration_connections"

    provider: Mapped[IntegrationProviderEnum] = mapped_column(
        Enum(IntegrationProviderEnum, native_enum=False),
        nullable=False,
        index=True,
    )
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    external_account_id: Mapped[str] = mapped_column(String(255), nullable=False)
    external_account_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    auth_type: Mapped[IntegrationAuthTypeEnum] = mapped_column(
        Enum(IntegrationAuthTypeEnum, native_enum=False),
        nullable=False,
    )
    encrypted_credentials: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encryption_key_version: Mapped[int] = mapped_column(Integer, nullable=False)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    status: Mapped[IntegrationStatusEnum] = mapped_column(
        Enum(IntegrationStatusEnum, native_enum=False),
        nullable=False,
        default=IntegrationStatusEnum.ACTIVE,
        index=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_health_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship(
        "Workspace",
        back_populates="integration_connections",
        lazy="raise",
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "provider",
            "external_account_id",
            name="uq_integration_connections_workspace_provider_account",
        ),
    )
