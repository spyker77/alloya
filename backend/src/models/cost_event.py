from uuid import UUID

from sqlalchemy import BigInteger, Enum, ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.common import CurrencyEnum
from src.models._base import AbstractBase


class CostEvent(AbstractBase):
    # Append-only COGS ledger — internal margin analysis only, never shown to customers.
    # call_id is NULL for workspace-scoped costs (crawls, embeddings); set for per-call costs.
    __tablename__ = "cost_events"

    category: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[CurrencyEnum] = mapped_column(
        Enum(CurrencyEnum, native_enum=False, length=64),
        nullable=False,
        default=CurrencyEnum.RUB,
    )
    source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    call_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
