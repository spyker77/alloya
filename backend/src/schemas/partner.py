from datetime import datetime

from pydantic import BaseModel, Field

from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum


class PartnerCustomer(BaseModel):
    label: str
    month_spend: int
    share: float
    commission: int


class PartnerAccrued(BaseModel):
    currency: str
    tier: PartnerTierEnum
    base_share: float
    active_mrr: int
    next_threshold: int | None
    retain_threshold: int | None
    protected_until: datetime | None
    gross_commission: int
    bonus_expires_at: datetime | None
    customers: list[PartnerCustomer]
    unresolved_refunds: int = Field(
        default=0,
        description="Оплаты с возвратами, требующими сверки исходного начисления",
    )


class PartnerStatementOut(BaseModel):
    period_start: datetime
    period_key: str
    currency: str
    tier: PartnerTierEnum
    gross_commission: int
    carry_in_minor: int
    payable_minor: int
    status: PartnerStatementStatusEnum
    paid_at: datetime | None
    paid_amount: int | None
    customers: list[PartnerCustomer]


class PartnerStatsResponse(BaseModel):
    referral_code: str
    accrued: list[PartnerAccrued]
    statements: list[PartnerStatementOut]


class MarkStatementPaidRequest(BaseModel):
    paid_amount: int = Field(gt=0)
    payout_reference: str | None = None
