from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.campaign import CallPurposeEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class CampaignAttestation(AbstractBase):
    __tablename__ = "campaign_attestations"
    __table_args__ = (UniqueConstraint("campaign_id", "text_version", name="uq_attestation_campaign_version"),)

    text_version: Mapped[str] = mapped_column(String(32), nullable=False)
    call_purpose: Mapped[CallPurposeEnum] = mapped_column(
        Enum(CallPurposeEnum, native_enum=False, length=32),
        nullable=False,
    )
    contact_count: Mapped[int] = mapped_column(Integer, nullable=False)
    contact_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    attested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    attested_ip: Mapped[str | None] = mapped_column(INET, nullable=True)

    campaign_id: Mapped[UUID] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    attested_by_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    campaign: Mapped["Campaign"] = relationship("Campaign", lazy="raise")
    workspace: Mapped["Workspace"] = relationship("Workspace", lazy="raise")
    attested_by: Mapped["User | None"] = relationship("User", lazy="raise")
