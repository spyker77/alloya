from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.common import CountryCodeEnum, CurrencyEnum, WorkspaceRoleEnum
from src.enums.partner import PartnerTierEnum
from src.models._base import AbstractBase


class Workspace(AbstractBase):
    __tablename__ = "workspaces"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    country_code: Mapped[CountryCodeEnum] = mapped_column(
        Enum(CountryCodeEnum, native_enum=False, length=64),
        nullable=False,
        default=CountryCodeEnum.RU,
        server_default=CountryCodeEnum.RU.value,
    )
    billing_currency: Mapped[CurrencyEnum] = mapped_column(
        Enum(CurrencyEnum, native_enum=False, length=64),
        nullable=False,
        default=CurrencyEnum.RUB,
    )
    attribution: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    referral_code: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True, index=True)
    partner_enrolled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    partner_tier: Mapped[PartnerTierEnum | None] = mapped_column(
        Enum(PartnerTierEnum, native_enum=False, length=32),
        nullable=True,
    )
    partner_tier_below_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    partner_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    memberships: Mapped[list["WorkspaceMembership"]] = relationship(
        "WorkspaceMembership",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    assistants: Mapped[list["Assistant"]] = relationship(
        "Assistant",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    teams: Mapped[list["Team"]] = relationship(
        "Team",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    calls: Mapped[list["Call"]] = relationship(
        "Call",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    api_keys: Mapped[list["APIKey"]] = relationship(
        "APIKey",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    invites: Mapped[list["WorkspaceInvite"]] = relationship(
        "WorkspaceInvite",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    phone_numbers: Mapped[list["PhoneNumber"]] = relationship(
        "PhoneNumber",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    knowledge_documents: Mapped[list["KnowledgeDocument"]] = relationship(
        "KnowledgeDocument",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    campaigns: Mapped[list["Campaign"]] = relationship(
        "Campaign",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    subscription: Mapped["Subscription | None"] = relationship(
        "Subscription",
        back_populates="workspace",
        uselist=False,
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    payments: Mapped[list["Payment"]] = relationship(
        "Payment",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    invoices: Mapped[list["Invoice"]] = relationship(
        "Invoice",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    legal_entity_profile: Mapped["LegalEntityProfile | None"] = relationship(
        "LegalEntityProfile",
        back_populates="workspace",
        uselist=False,
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    integration_connections: Mapped[list["IntegrationConnection"]] = relationship(
        "IntegrationConnection",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )
    mcp_connections: Mapped[list["McpConnection"]] = relationship(
        "McpConnection",
        back_populates="workspace",
        cascade="save-update, merge",
        passive_deletes="all",
        lazy="raise",
    )


class WorkspaceInvite(AbstractBase):
    __tablename__ = "workspace_invites"

    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    role: Mapped[WorkspaceRoleEnum] = mapped_column(
        Enum(WorkspaceRoleEnum, native_enum=False, length=64),
        nullable=False,
        default=WorkspaceRoleEnum.MEMBER,
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uses: Mapped[int] = mapped_column(Integer, default=0)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_by_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="invites", lazy="raise")
    created_by: Mapped["User | None"] = relationship("User", lazy="raise")
