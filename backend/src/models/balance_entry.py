from uuid import UUID

from sqlalchemy import BigInteger, Enum, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.billing import BalanceReasonEnum
from src.enums.common import CurrencyEnum
from src.models._base import AbstractBase


class BalanceEntry(AbstractBase):
    __tablename__ = "balance_entries"

    delta_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reason: Mapped[BalanceReasonEnum] = mapped_column(
        Enum(BalanceReasonEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
    )
    currency: Mapped[CurrencyEnum] = mapped_column(
        Enum(CurrencyEnum, native_enum=False, length=64),
        nullable=False,
        default=CurrencyEnum.RUB,
    )
    shortfall_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    detail: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subscription_id: Mapped[UUID] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
