from enum import StrEnum


class BillingIntervalEnum(StrEnum):
    MONTHLY = "monthly"
    YEARLY = "yearly"


# Slug of the hidden "trial" BillingPlan row seeded by the initial migration;
# signup attaches a TRIALING Subscription keyed by this slug.
TRIAL_PLAN_SLUG = "trial"


class InvoiceStatusEnum(StrEnum):
    # Invoices are generated atomically on renewal/plan-change, so no "draft" stage.
    # VOIDED is reserved for refund/chargeback audit trails.
    FINALIZED = "finalized"
    VOIDED = "voided"


class SubscriptionStatusEnum(StrEnum):
    TRIALING = "trialing"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    CANCELLED = "cancelled"


class PaymentStatusEnum(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REFUNDED = "refunded"


class PaymentProviderEnum(StrEnum):
    CLOUDPAYMENTS = "cloudpayments"
    BEPAID = "bepaid"
    BANK_TRANSFER = "bank_transfer"


class LegalFormEnum(StrEnum):
    LLC = "llc"  # ООО
    IP = "ip"  # ИП (Индивидуальный предприниматель)
    JSC = "jsc"  # АО / ПАО
    NONPROFIT = "nonprofit"  # НКО, фонд, АНО


class LegalEntityProfileStatusEnum(StrEnum):
    DRAFT = "draft"
    INVOICE_REQUESTED = "invoice_requested"
    INVOICED = "invoiced"
    PAID = "paid"


class CostCategoryEnum(StrEnum):
    REALTIME_TOKENS = "realtime_tokens"
    OUTCOME_CLASSIFICATION = "outcome_classification"
    SENTIMENT_ANALYSIS = "sentiment_analysis"
    TIME_PARSING = "time_parsing"
    EMBEDDING = "embedding"
    TELEPHONY_VOICE = "telephony_voice"
    TELEPHONY_SMS = "telephony_sms"
    PHONE_NUMBER_RENTAL = "phone_number_rental"
    PLAYGROUND = "playground"
    DOCUMENT_EXTRACTION = "document_extraction"
    WEBSITE_CRAWL = "website_crawl"
    SELF_LEARNING = "self_learning"
