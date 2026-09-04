from enum import StrEnum


class PartnerTierEnum(StrEnum):
    CONSULTANT = "consultant"
    INTEGRATOR = "integrator"
    STRATEGIST = "strategist"


class PartnerStatementStatusEnum(StrEnum):
    CONFIRMED = "confirmed"
    PAID = "paid"
