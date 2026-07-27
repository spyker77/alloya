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


class PaymentProviderEnum(StrEnum):
    CLOUDPAYMENTS = "cloudpayments"
    BEPAID = "bepaid"
    BANK_TRANSFER = "bank_transfer"
    TBANK_BUSINESS = "tbank_business"
    TOCHKA_BUSINESS = "tochka_business"


class PaymentChannelEnum(StrEnum):
    INVOICE = "invoice"
    SBP_B2B = "sbp_b2b"
    WIRE = "wire"


class LegalFormEnum(StrEnum):
    # RU
    RU_LLC = "ru_llc"  # ООО
    RU_IP = "ru_ip"  # ИП — индивидуальный предприниматель
    RU_JSC = "ru_jsc"  # АО / ПАО
    RU_NONPROFIT = "ru_nonprofit"  # НКО, фонд, АНО
    # BY — starting set; confirm the full taxonomy with legal before BY launch.
    BY_LLC = "by_llc"  # ООО
    BY_IP = "by_ip"  # ИП
    BY_UNITARY = "by_unitary"  # УП / ЧУП — унитарное предприятие
    # KZ — starting set; confirm the full taxonomy with legal before KZ launch.
    KZ_LLP = "kz_llp"  # ТОО — товарищество с ограниченной ответственностью
    KZ_IP = "kz_ip"  # ИП
    KZ_JSC = "kz_jsc"  # АО


class TaxIdKindEnum(StrEnum):
    INN_RU_ORG = "inn_ru_org"  # 10 digits — ООО / АО / НКО
    INN_RU_IP = "inn_ru_ip"  # 12 digits
    UNP_BY = "unp_by"  # 9 digits
    BIN_KZ = "bin_kz"  # 12 digits
    IIN_KZ = "iin_kz"  # 12 digits


class LegalEntityProfileStatusEnum(StrEnum):
    DRAFT = "draft"
    INVOICE_REQUESTED = "invoice_requested"
    INVOICED = "invoiced"
    PAID = "paid"


class CostCategoryEnum(StrEnum):
    REALTIME_TOKENS = "realtime_tokens"
    OUTCOME_CLASSIFICATION = "outcome_classification"
    CONTROL_PLANE = "control_plane"
    KB_RETRIEVAL = "kb_retrieval"
    SENTIMENT_ANALYSIS = "sentiment_analysis"
    FRAUD_DETECTION = "fraud_detection"
    TIME_PARSING = "time_parsing"
    EMBEDDING = "embedding"
    TELEPHONY_VOICE = "telephony_voice"
    TELEPHONY_TRANSFER = "telephony_transfer"
    TELEPHONY_SMS = "telephony_sms"
    PHONE_NUMBER_RENTAL = "phone_number_rental"
    PLAYGROUND = "playground"
    SELF_LEARNING = "self_learning"
    SELF_LEARNING_DEDUP = "self_learning_dedup"
    REFUND_CLAWBACK = "refund_clawback"
    CUSTOMER_CALL_CHARGE = "customer_call_charge"


class PlanChangeDirectionEnum(StrEnum):
    UPGRADE = "upgrade"
    DOWNGRADE = "downgrade"
    NO_CHANGE = "no_change"
