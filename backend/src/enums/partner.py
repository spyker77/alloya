from enum import StrEnum


class PartnerTierEnum(StrEnum):
    CONSULTANT = "consultant"
    INTEGRATOR = "integrator"
    STRATEGIST = "strategist"


class PartnerStatementStatusEnum(StrEnum):
    CONFIRMED = "confirmed"  # period closed, amount frozen, awaiting payout
    PAID = "paid"  # payout recorded
