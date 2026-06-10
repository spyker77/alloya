from enum import StrEnum


class PartnerStatementStatusEnum(StrEnum):
    CONFIRMED = "confirmed"  # period closed, amount frozen, awaiting payout
    PAID = "paid"  # payout recorded
