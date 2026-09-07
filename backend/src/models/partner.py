from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.common import CurrencyEnum
from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum
from src.models._base import AbstractBase


class PartnerStatement(AbstractBase):
    __tablename__ = "partner_statements"
    __table_args__ = (
        UniqueConstraint("partner_workspace_id", "period_start", "currency", name="uq_partner_statement_period"),
    )

    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency: Mapped[CurrencyEnum] = mapped_column(Enum(CurrencyEnum, native_enum=False, length=64), nullable=False)
    tier: Mapped[PartnerTierEnum] = mapped_column(Enum(PartnerTierEnum, native_enum=False, length=32), nullable=False)
    gross_commission: Mapped[int] = mapped_column(BigInteger, nullable=False)
    carry_in_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", default=0)
    line_items: Mapped[list[dict]] = mapped_column(JSONB(none_as_null=True), nullable=False, default=list)
    status: Mapped[PartnerStatementStatusEnum] = mapped_column(
        Enum(PartnerStatementStatusEnum, native_enum=False, length=32),
        nullable=False,
        default=PartnerStatementStatusEnum.CONFIRMED,
        index=True,
    )
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    payout_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)
    partner_workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)


class PartnerCommissionAllocation(AbstractBase):
    __tablename__ = "partner_commission_allocations"
    __table_args__ = (
        CheckConstraint("basis_minor >= 0", name="ck_partner_allocation_basis_nonnegative"),
        CheckConstraint("refunded_before_close_minor >= 0", name="ck_partner_allocation_refunded_nonnegative"),
        CheckConstraint(
            "commission_minor >= 0 AND commission_minor <= basis_minor",
            name="ck_partner_allocation_commission_bounded",
        ),
        CheckConstraint("rate_percent BETWEEN 0 AND 100", name="ck_partner_allocation_rate_bounded"),
    )

    customer_workspace_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    currency: Mapped[CurrencyEnum] = mapped_column(Enum(CurrencyEnum, native_enum=False, length=64), nullable=False)
    basis_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    refunded_before_close_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rate_percent: Mapped[int] = mapped_column(Integer, nullable=False)
    commission_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)

    payment_id: Mapped[UUID] = mapped_column(
        ForeignKey("payments.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    statement_id: Mapped[UUID] = mapped_column(
        ForeignKey("partner_statements.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


def payable_minor(statement: PartnerStatement) -> int:
    return max(0, statement.gross_commission + statement.carry_in_minor)


def carry_out_minor(statement: PartnerStatement) -> int:
    return min(0, statement.gross_commission + statement.carry_in_minor)
