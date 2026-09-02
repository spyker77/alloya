from enum import StrEnum


class BillingIntervalEnum(StrEnum):
    MONTHLY = "monthly"
    YEARLY = "yearly"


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


class EntitlementHoldReasonEnum(StrEnum):
    CHARGE_OUTCOME_UNKNOWN = "charge_outcome_unknown"


class PaymentStatusEnum(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class PaymentProviderEnum(StrEnum):
    CLOUDPAYMENTS = "cloudpayments"
    BEPAID = "bepaid"
    TBANK_BUSINESS = "tbank_business"
    TOCHKA_BUSINESS = "tochka_business"


class PaymentChannelEnum(StrEnum):
    INVOICE = "invoice"
    SBP_B2B = "sbp_b2b"
    WIRE = "wire"


class PaymentInitiatorEnum(StrEnum):
    CUSTOMER = "customer"
    SYSTEM = "system"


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


class BalanceReasonEnum(StrEnum):
    TOPUP = "topup"
    PLAN_CHANGE_CHARGE = "plan_change_charge"
    PLAN_CHANGE_CREDIT = "plan_change_credit"
    RENEWAL_CHARGE = "renewal_charge"
    RENEWAL_CHARGE_REFUND = "renewal_charge_refund"
    CALL_CHARGE = "call_charge"
    PHONE_RENTAL = "phone_rental"
    PHONE_RENTAL_REFUND = "phone_rental_refund"
    REFUND_CLAWBACK = "refund_clawback"


class CostCategoryEnum(StrEnum):
    REALTIME_TOKENS = "realtime_tokens"
    CONTROL_PLANE = "control_plane"
    POST_CALL_ANALYSIS = "post_call_analysis"
    FRAUD_DETECTION = "fraud_detection"
    TIME_PARSING = "time_parsing"
    HANDOVER_TRANSCRIPTION = "handover_transcription"
    TELEPHONY_VOICE = "telephony_voice"
    TELEPHONY_TRANSFER = "telephony_transfer"
    TELEPHONY_SMS = "telephony_sms"
    PHONE_NUMBER_RENTAL = "phone_number_rental"
    PLAYGROUND = "playground"
    SELF_LEARNING = "self_learning"
    SELF_LEARNING_DEDUP = "self_learning_dedup"
    CUSTOMER_CALL_CHARGE = "customer_call_charge"
    CALL_LABELING = "call_labeling"
    KB_RETRIEVAL = "kb_retrieval"
    TOOL_SELECTION = "tool_selection"
    SPEECH_SYNTHESIS = "speech_synthesis"


REVENUE_COST_CATEGORIES = frozenset({CostCategoryEnum.CUSTOMER_CALL_CHARGE})
VENDOR_SPEND_CATEGORIES = frozenset(
    {
        CostCategoryEnum.REALTIME_TOKENS,
        CostCategoryEnum.CONTROL_PLANE,
        CostCategoryEnum.POST_CALL_ANALYSIS,
        CostCategoryEnum.FRAUD_DETECTION,
        CostCategoryEnum.TIME_PARSING,
        CostCategoryEnum.HANDOVER_TRANSCRIPTION,
        CostCategoryEnum.TELEPHONY_VOICE,
        CostCategoryEnum.TELEPHONY_TRANSFER,
        CostCategoryEnum.TELEPHONY_SMS,
        CostCategoryEnum.PHONE_NUMBER_RENTAL,
        CostCategoryEnum.PLAYGROUND,
        CostCategoryEnum.SELF_LEARNING,
        CostCategoryEnum.SELF_LEARNING_DEDUP,
        CostCategoryEnum.CALL_LABELING,
        CostCategoryEnum.KB_RETRIEVAL,
        CostCategoryEnum.TOOL_SELECTION,
        CostCategoryEnum.SPEECH_SYNTHESIS,
    }
)


class PlanChangeDirectionEnum(StrEnum):
    UPGRADE = "upgrade"
    DOWNGRADE = "downgrade"
    NO_CHANGE = "no_change"
