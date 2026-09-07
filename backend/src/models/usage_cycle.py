from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models._base import AbstractBase


class SubscriptionUsageCycle(AbstractBase):
    __tablename__ = "subscription_usage_cycles"
    __table_args__ = (
        UniqueConstraint("subscription_id", "starts_at", name="uq_subscription_usage_cycles_start"),
        CheckConstraint("bundle_seconds_used >= 0", name="ck_subscription_usage_cycles_bundle_nonneg"),
    )

    subscription_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    bundle_seconds_used: Mapped[int] = mapped_column(BigInteger, nullable=False)
    bundle_adjustment_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False)
    debit_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
