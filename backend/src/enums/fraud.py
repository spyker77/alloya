from enum import StrEnum


class FraudRiskLevelEnum(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNCERTAIN = "uncertain"
