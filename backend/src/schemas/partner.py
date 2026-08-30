from datetime import datetime

from pydantic import BaseModel, Field

from src.enums.partner import PartnerTierEnum


class PartnerCustomer(BaseModel):
    label: str  # stable pseudonym ("Клиент A1B2C3") — real workspace names are never exposed to partners
    month_spend: int  # minor units (kopecks)
    share: float  # base tier share applied (the §4.5 bonus is partner-level, see PartnerAccrued.bonus_expires_at)
    commission: int  # minor units


class PartnerAccrued(BaseModel):
    currency: str
    tier: PartnerTierEnum
    base_share: float
    active_mrr: int  # minor units
    next_threshold: int | None  # minor units; None at the top tier
    retain_threshold: int | None  # minor units
    protected_until: datetime | None
    gross_commission: int  # minor units
    bonus_expires_at: datetime | None  # §4.5 partner-level starter-bonus window end, when active
    customers: list[PartnerCustomer]


class PartnerStatementOut(BaseModel):
    period_start: datetime
    currency: str
    tier: PartnerTierEnum
    gross_commission: int  # minor units
    carry_in_minor: int  # negative balance brought forward from earlier periods
    payable_minor: int  # what we actually owe this period after the carry
    status: str
    paid_at: datetime | None
    paid_amount: int | None
    customers: list[PartnerCustomer]  # the frozen line items — what each customer paid and earned


class PartnerStatsResponse(BaseModel):
    referral_code: str
    accrued: list[PartnerAccrued]  # per currency
    statements: list[PartnerStatementOut]


class MarkStatementPaidRequest(BaseModel):
    paid_amount: int = Field(gt=0)  # minor units
    payout_reference: str | None = None
