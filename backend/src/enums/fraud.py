from enum import StrEnum


class FraudRiskLevelEnum(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNCERTAIN = "uncertain"


class FraudCategoryEnum(StrEnum):
    BANK_IMPERSONATION = "bank_impersonation"
    GOV_IMPERSONATION = "gov_impersonation"
    OTP_PHISHING = "otp_phishing"
    SAFE_ACCOUNT_SCAM = "safe_account_scam"
    INVESTMENT_SCAM = "investment_scam"
    PROHIBITED_GOODS = "prohibited_goods"
    BULK_SPAM = "bulk_spam"
    THREATS = "threats"
