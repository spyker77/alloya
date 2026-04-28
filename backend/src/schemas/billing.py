from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.enums.billing import (
    BillingIntervalEnum,
    InvoiceStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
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
    yearly_price: int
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
    billing_interval: BillingIntervalEnum
    current_period_start: datetime
    # null for TRIALING (minute-bounded, no wall-clock expiry).
    current_period_end: datetime | None
    cancel_at_period_end: bool
    cancelled_at: datetime | None
    # Spend cap in minor units (kopecks for RUB, kapejka for BYN, tiyn for KZT); null = unlimited.
    spend_cap: int | None
    credit_balance: int
    auto_reload_enabled: bool
    auto_reload_threshold_minor: int | None
    auto_reload_amount_minor: int | None
    plan_id: UUID
    workspace_id: UUID
    created_at: datetime
    updated_at: datetime


class SubscriptionWithPlanResponse(SubscriptionResponse):
    plan: BillingPlanResponse


class SubscribeRequest(BaseModel):
    plan_id: UUID
    payment_provider: PaymentProviderEnum
    billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY
    success_url: str = Field(..., max_length=2048)
    fail_url: str = Field(..., max_length=2048)

    @field_validator("success_url", "fail_url")
    @classmethod
    def validate_url_scheme(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("URL must use HTTPS scheme")
        return v


class CancelSubscriptionRequest(BaseModel):
    immediate: bool = Field(
        default=False,
        description="If true, cancel immediately. Otherwise, cancel at end of billing period.",
    )


class CheckoutResponse(BaseModel):
    # Widget flows use checkout_token; hosted-page flows use redirect_url.
    checkout_token: str | None
    redirect_url: str | None
    payment_id: UUID


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    amount: int
    currency: CurrencyEnum
    status: PaymentStatusEnum
    description: str | None
    payment_provider: PaymentProviderEnum
    provider_transaction_id: str | None
    paid_at: datetime | None
    refunded_at: datetime | None
    workspace_id: UUID
    subscription_id: UUID | None
    created_at: datetime


class PaymentMethodResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    payment_provider: PaymentProviderEnum
    card_last_four: str | None
    card_brand: str | None
    card_expiry_month: int | None
    card_expiry_year: int | None
    is_default: bool
    created_at: datetime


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
    billing_interval: BillingIntervalEnum = BillingIntervalEnum.MONTHLY


class ChangePlanResponse(BaseModel):
    subscription: SubscriptionResponse
    invoice: InvoiceResponse | None
    credit_applied: int
    amount_charged: int
    message: str


class SpendCapUpdateRequest(BaseModel):
    spend_cap: int | None = Field(None, ge=0)


class AutoReloadUpdateRequest(BaseModel):
    enabled: bool
    threshold_minor: int | None = Field(None, ge=0)
    amount_minor: int | None = Field(None, ge=0)


class TopupRequest(BaseModel):
    amount: int = Field(..., ge=10_000, description="Topup amount in minor units (kopecks for RUB, etc.)")
    payment_provider: PaymentProviderEnum
    success_url: str = Field(..., max_length=2048)
    fail_url: str = Field(..., max_length=2048)

    @field_validator("success_url", "fail_url")
    @classmethod
    def validate_url_scheme(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("URL must use HTTPS scheme")
        return v


class TrialSummaryResponse(BaseModel):
    # Trial is minute-bounded (no countdown). used_minutes is rounded up so UI
    # and admit check always agree on at-cap state.
    plan_name: str
    included_minutes: int
    used_minutes: int
    remaining_minutes: int
    at_cap: bool


class BillingOverviewResponse(BaseModel):
    subscription: SubscriptionWithPlanResponse | None
    payment_methods: list[PaymentMethodResponse]
    recent_payments: list[PaymentResponse]
    trial: TrialSummaryResponse | None = None
    period_billed_minor: int = 0
    period_seconds_used: int = 0
