from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.enums.billing import (
    InvoiceStatusEnum,
    PaymentProviderEnum,
    PaymentRecoveryActionEnum,
    PaymentRecoveryStateEnum,
    PaymentStatusEnum,
    PlanChangeDirectionEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum


class BillingPlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    tier: str
    description: str | None
    monthly_price: int
    currency: CurrencyEnum
    included_minutes: int
    price_per_extra_minute: int
    is_active: bool


class SubscriptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: SubscriptionStatusEnum
    payment_provider: PaymentProviderEnum | None
    billing_anchor_day: int
    current_period_start: datetime
    current_period_end: datetime | None
    cancel_at_period_end: bool
    cancelled_at: datetime | None
    next_retry_at: datetime | None = None
    spend_cap: int | None
    credit_balance: int
    plan_id: UUID
    workspace_id: UUID
    created_at: datetime
    updated_at: datetime


class SubscriptionWithPlanResponse(SubscriptionResponse):
    plan: BillingPlanResponse


class SubscribeRequest(BaseModel):
    plan_id: UUID
    payment_provider: PaymentProviderEnum
    success_url: str = Field(..., max_length=2048)
    fail_url: str = Field(..., max_length=2048)

    @field_validator("success_url", "fail_url")
    @classmethod
    def validate_url_scheme(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("URL must use HTTPS scheme")
        return v


class CheckoutResponse(BaseModel):
    checkout_token: str | None
    redirect_url: str | None
    payment_id: UUID


class PaymentRecoveryResponse(BaseModel):
    state: PaymentRecoveryStateEnum
    can_check_status: bool
    action: PaymentRecoveryActionEnum | None
    action_url: str | None


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    amount: int
    received_amount: int | None
    refunded_amount: int
    wallet_credit_minor: int
    reconciliation_required: bool
    currency: CurrencyEnum
    status: PaymentStatusEnum
    description: str | None
    payment_provider: PaymentProviderEnum
    provider_transaction_id: str | None
    paid_at: datetime | None
    workspace_id: UUID
    subscription_id: UUID | None
    plan_id: UUID | None
    created_at: datetime
    recovery: PaymentRecoveryResponse | None = None


class InvoiceLineItemResponse(BaseModel):
    type: str
    description: str
    amount: int
    quantity: int = 1


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    number: str
    period_start: datetime
    period_end: datetime
    line_items: list[InvoiceLineItemResponse]
    subtotal: int
    credit_applied: int
    total: int
    currency: CurrencyEnum
    status: InvoiceStatusEnum
    issued_at: datetime | None
    workspace_id: UUID
    subscription_id: UUID | None
    payment_id: UUID | None
    created_at: datetime


class ChangePlanRequest(BaseModel):
    new_plan_id: UUID


class ScheduledPlanChangeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    plan: BillingPlanResponse
    applies_at: datetime


class ChangePlanResponse(BaseModel):
    subscription: SubscriptionResponse
    invoice: InvoiceResponse | None
    scheduled_change: ScheduledPlanChangeResponse | None
    credit_applied: int
    amount_charged: int
    message: str


class PlanChangePreviewResponse(BaseModel):
    direction: PlanChangeDirectionEnum
    applies_at: datetime | None
    net_charge: int
    net_credit: int
    credit_for_remaining: int
    new_prorated_cost: int
    requires_topup: bool
    shortfall: int
    currency: CurrencyEnum


class SpendCapUpdateRequest(BaseModel):
    spend_cap: int | None = Field(None, ge=1)


class TopupRequest(BaseModel):
    amount: int = Field(
        ..., ge=10_000, le=100_000_000, description="Topup amount in minor units (kopecks for RUB, etc.)"
    )
    payment_provider: PaymentProviderEnum
    success_url: str = Field(..., max_length=2048)
    fail_url: str = Field(..., max_length=2048)

    @field_validator("success_url", "fail_url")
    @classmethod
    def validate_url_scheme(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("URL must use HTTPS scheme")
        return v


class WireTopupRequest(BaseModel):
    amount: int = Field(..., ge=10_000, le=100_000_000, description="Topup amount in minor units (kopecks)")


class TopupInvoiceResponse(BaseModel):
    payment_id: UUID
    amount: int
    invoice_number: str | None
    pdf_url: str | None
    incoming_invoice_url: str | None


class TrialSummaryResponse(BaseModel):
    plan_name: str
    included_minutes: int
    used_minutes: int
    remaining_minutes: int
    at_cap: bool


class BillingOverviewResponse(BaseModel):
    subscription: SubscriptionWithPlanResponse | None
    recent_payments: list[PaymentResponse]
    blocking_payment: PaymentResponse | None = None
    included_seconds_remaining: int
    included_seconds_total: int
    trial: TrialSummaryResponse | None = None
    cycle_billed_minor: int = 0
    cycle_seconds_used: int = 0
    monthly_burn_minor: int = 0
    calls_admitted: bool = True
    calls_blocked_i18n_key: str | None = None
    renewal_price_minor: int = 0
    renewal_credit_minor: int = 0
    autopay_enabled: bool = False
    can_change_plan: bool
    can_cancel_scheduled_change: bool
    can_subscribe: bool
    can_topup: bool
    can_cancel: bool
    can_resume: bool
    cancel_is_immediate: bool
    numbers_released_by_cancel: int
    scheduled_change: ScheduledPlanChangeResponse | None
    usage_cycle_end: datetime | None
    card_provider: PaymentProviderEnum
    wire_invoice_term_days: int
    access_terminates_at: datetime | None
