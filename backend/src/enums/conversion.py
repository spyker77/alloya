from enum import StrEnum


class ConversionStatusEnum(StrEnum):
    PENDING = "pending"
    UPLOADED = "uploaded"
    FAILED = "failed"


class ConversionGoalEnum(StrEnum):
    PAID_SUBSCRIPTION = "paid_subscription"
    ACTIVATION = "activation"
    FIRST_SUBSCRIPTION_PURCHASE = "first_subscription_purchase"
    FIRST_RESOLVED_CALL = "first_resolved_call"
