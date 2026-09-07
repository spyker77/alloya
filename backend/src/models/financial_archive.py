from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.billing import TaxIdKindEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum
from src.enums.partner import PartnerTierEnum
from src.models._base import AbstractBase


class FinancialArchive(AbstractBase):
    __tablename__ = "financial_archives"
    __table_args__ = (CheckConstraint("wallet_balance_minor >= 0", name="ck_financial_archive_wallet_nonnegative"),)

    workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, unique=True)
    subscription_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    country_code: Mapped[CountryCodeEnum] = mapped_column(
        Enum(CountryCodeEnum, native_enum=False, length=64),
        nullable=False,
    )
    currency: Mapped[CurrencyEnum] = mapped_column(Enum(CurrencyEnum, native_enum=False, length=64), nullable=False)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retain_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    retention_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wallet_balance_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    service_paid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    partner_enrolled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    partner_tier: Mapped[PartnerTierEnum | None] = mapped_column(
        Enum(PartnerTierEnum, native_enum=False, length=64),
        nullable=True,
    )
    partner_tier_below_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    partner_closed_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    legal_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    tax_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tax_id_kind: Mapped[TaxIdKindEnum | None] = mapped_column(
        Enum(TaxIdKindEnum, native_enum=False, length=64),
        nullable=True,
    )
    legal_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    obligations_resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_reference: Mapped[str | None] = mapped_column(String(500), nullable=True)
