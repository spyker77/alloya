from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, Integer, String, Uuid
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.campaign import CallPurposeEnum, CampaignAttestationReasonEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class CampaignAttestation(AbstractBase):
    __tablename__ = "campaign_attestations"

    text_version: Mapped[str] = mapped_column(String(32), nullable=False)
    call_purpose: Mapped[CallPurposeEnum] = mapped_column(
        Enum(CallPurposeEnum, native_enum=False, length=32),
        nullable=False,
    )
    contact_count: Mapped[int] = mapped_column(Integer, nullable=False)
    contact_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    attested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    attested_ip: Mapped[str | None] = mapped_column(INET, nullable=True)
    reason: Mapped[CampaignAttestationReasonEnum] = mapped_column(
        Enum(CampaignAttestationReasonEnum, native_enum=False, length=32),
        nullable=False,
        default=CampaignAttestationReasonEnum.USER_ATTESTED,
    )
    derived_from_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    campaign_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    attested_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
