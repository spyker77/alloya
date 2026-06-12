from enum import StrEnum


class ConversionStatusEnum(StrEnum):
    PENDING = "pending"
    UPLOADED = "uploaded"
    FAILED = "failed"


class ConversionGoalEnum(StrEnum):
    PAID_SUBSCRIPTION = "paid_subscription"
    ACTIVATION = "activation"
