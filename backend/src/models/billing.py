from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.enums.billing import (
    EntitlementHoldReasonEnum,
    InvoiceStatusEnum,
    LegalEntityProfileStatusEnum,
    LegalFormEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
    TaxIdKindEnum,
)
from src.enums.common import CurrencyEnum
from src.models._base import AbstractBase
from src.utils.time_utils import utcnow


class BillingPlan(AbstractBase):
    __tablename__ = "billing_plans"
    __table_args__ = (
        UniqueConstraint("slug", "version", name="uq_billing_plans_slug_version"),
        Index(
            "uq_billing_plans_one_current_version",
            "slug",
            unique=True,
            postgresql_where=text("is_current"),
        ),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    tier: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    monthly_price: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    currency: Mapped[CurrencyEnum] = mapped_column(
        Enum(CurrencyEnum, native_enum=False, length=64),
        nullable=False,
        default=CurrencyEnum.RUB,
    )
    included_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    price_per_extra_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    subscriptions: Mapped[list["Subscription"]] = relationship(
        "Subscription",
        back_populates="plan",
        foreign_keys="Subscription.plan_id",
        lazy="raise",
    )


class Subscription(AbstractBase):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint("credit_balance >= 0", name="ck_subscriptions_credit_balance_nonneg"),
        CheckConstraint("cycle_bundle_seconds_used >= 0", name="ck_subscriptions_cycle_bundle_seconds_nonneg"),
        CheckConstraint("cycle_bundle_credit_seconds >= 0", name="ck_subscriptions_bundle_credit_nonneg"),
        CheckConstraint(
            "(entitlement_hold_until IS NULL) = (entitlement_hold_reason IS NULL)",
            name="ck_subscriptions_entitlement_hold_complete",
        ),
    )

    status: Mapped[SubscriptionStatusEnum] = mapped_column(
        Enum(SubscriptionStatusEnum, native_enum=False, length=64),
        nullable=False,
        default=SubscriptionStatusEnum.TRIALING,
        index=True,
    )
    payment_provider: Mapped[PaymentProviderEnum | None] = mapped_column(
        Enum(PaymentProviderEnum, native_enum=False, length=64),
        nullable=True,
    )
    billing_anchor_day: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    usage_anchor_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    funding_payment_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    current_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    usage_cycle_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    trial_granted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dunning_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    entitlement_hold_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    entitlement_hold_reason: Mapped[EntitlementHoldReasonEnum | None] = mapped_column(
        Enum(EntitlementHoldReasonEnum, native_enum=False, length=64),
        nullable=True,
    )
    credit_balance: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cycle_debit_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cycle_bundle_seconds_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0", default=0)
    cycle_bundle_credit_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", default=0)
    spend_cap: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    provider_token: Mapped[str | None] = mapped_column(String(255), nullable=True)
    low_balance_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    access_suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    plan_id: Mapped[UUID] = mapped_column(
        ForeignKey("billing_plans.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    pending_plan_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("billing_plans.id", ondelete="RESTRICT"),
        nullable=True,
    )
    previous_plan_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("billing_plans.id", ondelete="RESTRICT"),
        nullable=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="subscription", lazy="raise")
    plan: Mapped["BillingPlan"] = relationship(
        "BillingPlan",
        back_populates="subscriptions",
        foreign_keys=[plan_id],
        lazy="raise",
    )
    previous_plan: Mapped["BillingPlan | None"] = relationship(
        "BillingPlan",
        foreign_keys=[previous_plan_id],
        lazy="raise",
    )


class Payment(AbstractBase):
    __tablename__ = "payments"
    __table_args__ = (
        Index(
            "ix_payments_provider_txn_unique",
            "payment_provider",
            "provider_transaction_id",
            unique=True,
            postgresql_where="provider_transaction_id IS NOT NULL",
        ),
    )

    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_amount: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    wallet_credit_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", default=0)
    reconciliation_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
        default=False,
    )
    refunded_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0", default=0)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    currency: Mapped[CurrencyEnum] = mapped_column(Enum(CurrencyEnum, native_enum=False, length=64), nullable=False)
    status: Mapped[PaymentStatusEnum] = mapped_column(
        Enum(PaymentStatusEnum, native_enum=False, length=64),
        nullable=False,
        default=PaymentStatusEnum.PENDING,
        index=True,
    )
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    payment_provider: Mapped[PaymentProviderEnum] = mapped_column(
        Enum(PaymentProviderEnum, native_enum=False, length=64),
        nullable=False,
    )
    provider_transaction_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    provider_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    service_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    service_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    partner_workspace_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True, index=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    subscription_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        index=True,
    )

    plan_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("billing_plans.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )


class PaymentRefund(AbstractBase):
    __tablename__ = "payment_refunds"
    __table_args__ = (
        Index(
            "ix_payment_refunds_provider_id_unique",
            "payment_id",
            "provider_refund_id",
            unique=True,
            postgresql_where="provider_refund_id IS NOT NULL",
        ),
    )

    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    provider_refund_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    payment_id: Mapped[UUID] = mapped_column(
        ForeignKey("payments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class PaymentReceipt(AbstractBase):
    __tablename__ = "payment_receipts"
    __table_args__ = (
        UniqueConstraint("payment_provider", "provider_receipt_id", name="uq_payment_receipts_provider_id"),
        CheckConstraint("amount_minor >= 0", name="ck_payment_receipts_amount_nonnegative"),
        CheckConstraint(
            "recognized_minor >= 0 AND recognized_minor <= amount_minor",
            name="ck_payment_receipts_recognized_bounded",
        ),
    )

    payment_provider: Mapped[PaymentProviderEnum] = mapped_column(
        Enum(PaymentProviderEnum, native_enum=False, length=64),
        nullable=False,
    )
    provider_receipt_id: Mapped[str] = mapped_column(String(255), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[CurrencyEnum] = mapped_column(Enum(CurrencyEnum, native_enum=False, length=64), nullable=False)
    recognized_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_reference: Mapped[str | None] = mapped_column(String(500), nullable=True)

    payment_id: Mapped[UUID] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), nullable=False, index=True)


class Invoice(AbstractBase):
    __tablename__ = "invoices"

    number: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)

    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    line_items: Mapped[list[dict]] = mapped_column(JSONB(none_as_null=True), nullable=False, default=list)
    subtotal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    credit_applied: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    currency: Mapped[CurrencyEnum] = mapped_column(
        Enum(CurrencyEnum, native_enum=False, length=64),
        nullable=False,
        default=CurrencyEnum.RUB,
    )
    status: Mapped[InvoiceStatusEnum] = mapped_column(
        Enum(InvoiceStatusEnum, native_enum=False, length=64),
        nullable=False,
        index=True,
    )
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    workspace_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    subscription_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        index=True,
    )

    payment_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("payments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    payment: Mapped["Payment | None"] = relationship("Payment", lazy="raise")


class LegalEntityProfile(AbstractBase):
    __tablename__ = "legal_entity_profiles"

    legal_form: Mapped[LegalFormEnum] = mapped_column(Enum(LegalFormEnum, native_enum=False, length=64), nullable=False)
    entity_name: Mapped[str] = mapped_column(String(500), nullable=False)
    tax_id: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    tax_id_kind: Mapped[TaxIdKindEnum] = mapped_column(
        Enum(TaxIdKindEnum, native_enum=False, length=64),
        nullable=False,
    )
    kpp: Mapped[str | None] = mapped_column(String(9), nullable=True)
    ogrn: Mapped[str | None] = mapped_column(String(15), nullable=True)
    legal_address: Mapped[str] = mapped_column(Text, nullable=False)
    contact_email: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[LegalEntityProfileStatusEnum] = mapped_column(
        Enum(LegalEntityProfileStatusEnum, native_enum=False, length=64),
        nullable=False,
        default=LegalEntityProfileStatusEnum.DRAFT,
        index=True,
    )
    invoice_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    invoice_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invoiced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    invoiced_via: Mapped[PaymentProviderEnum | None] = mapped_column(
        Enum(PaymentProviderEnum, native_enum=False, length=64),
        nullable=True,
    )

    workspace_id: Mapped[UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )

    workspace: Mapped["Workspace"] = relationship("Workspace", back_populates="legal_entity_profile", lazy="raise")


RENEWAL_DUE_LEAD = timedelta(hours=24)
RENEWAL_GRACE = timedelta(days=1)
LOW_BALANCE_THRESHOLD_MINOR = 50_000
LOW_BALANCE_ALERT_COOLDOWN = timedelta(hours=24)


def should_alert_low_balance(subscription: Subscription) -> bool:
    if subscription.credit_balance >= LOW_BALANCE_THRESHOLD_MINOR:
        return False
    last = subscription.low_balance_notified_at
    return last is None or utcnow() - last >= LOW_BALANCE_ALERT_COOLDOWN


def mark_low_balance_alert(subscription: Subscription) -> bool:
    if not should_alert_low_balance(subscription):
        return False
    subscription.low_balance_notified_at = utcnow()
    return True
