from uuid import UUID

from sqlalchemy import BigInteger, Enum, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.enums.common import CurrencyEnum
from src.models._base import AbstractBase


class CostEvent(AbstractBase):
    __tablename__ = "cost_events"
    __table_args__ = (
        Index(
            "uq_cost_events_telephony_voice",
            "call_id",
            text("(detail ->> 'call_sid')"),
            unique=True,
            postgresql_where="category = 'telephony_voice' AND (detail ->> 'call_sid') IS NOT NULL",
        ),
        Index(
            "uq_cost_events_telephony_sms",
            "call_id",
            text("(detail ->> 'message_sid')"),
            unique=True,
            postgresql_where="category = 'telephony_sms' AND (detail ->> 'message_sid') IS NOT NULL",
        ),
        Index(
            "uq_cost_events_customer_call_charge",
            "call_id",
            unique=True,
            postgresql_where="category = 'customer_call_charge' AND call_id IS NOT NULL",
        ),
        Index(
            "uq_cost_events_telephony_transfer",
            "call_id",
            unique=True,
            postgresql_where="category = 'telephony_transfer' AND call_id IS NOT NULL",
        ),
        Index(
            "uq_cost_events_telephony_marking",
            "call_id",
            unique=True,
            postgresql_where="category = 'telephony_marking' AND call_id IS NOT NULL",
        ),
    )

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
