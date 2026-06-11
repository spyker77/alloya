from enum import StrEnum


class ConversionStatusEnum(StrEnum):
    PENDING = "pending"  # awaiting upload to Metrica
    UPLOADED = "uploaded"  # accepted by Metrica
    FAILED = "failed"  # unmatchable or exhausted retries


class ConversionGoalEnum(StrEnum):
    PAID_SUBSCRIPTION = "paid_subscription"  # JS-event goal identifier configured Metrica-side
