from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, UniqueConstraint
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
    gross_commission: Mapped[int] = mapped_column(Integer, nullable=False)  # minor units
    carry_in_minor: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    line_items: Mapped[list[dict]] = mapped_column(JSONB(none_as_null=True), nullable=False, default=list)
    status: Mapped[PartnerStatementStatusEnum] = mapped_column(
        Enum(PartnerStatementStatusEnum, native_enum=False, length=32),
        nullable=False,
        default=PartnerStatementStatusEnum.CONFIRMED,
        index=True,
    )
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)  # minor units actually paid
    payout_reference: Mapped[str | None] = mapped_column(String(255), nullable=True)

    partner_workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def payable_minor(statement: PartnerStatement) -> int:
    return max(0, statement.gross_commission + statement.carry_in_minor)


def carry_out_minor(statement: PartnerStatement) -> int:
    return min(0, statement.gross_commission + statement.carry_in_minor)
