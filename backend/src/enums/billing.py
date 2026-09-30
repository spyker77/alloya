from enum import StrEnum

TRIAL_PLAN_SLUG = "trial"


class InvoiceStatusEnum(StrEnum):
    FINALIZED = "finalized"
    VOIDED = "voided"


class SubscriptionStatusEnum(StrEnum):
    TRIALING = "trialing"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    CANCELLED = "cancelled"


class EntitlementHoldReasonEnum(StrEnum):
    CHARGE_OUTCOME_UNKNOWN = "charge_outcome_unknown"
    CARD_RETRY = "card_retry"
    PROVIDER_RETRY = "provider_retry"
    INVOICE_TERM = "invoice_term"


class PaymentStatusEnum(StrEnum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class PaymentReviewVerdictEnum(StrEnum):
    REFUNDED = "refunded"
    APPLIED_TO_WALLET = "applied_to_wallet"
    NOT_CAPTURED = "not_captured"


class PaymentRecoveryStateEnum(StrEnum):
    AWAITING_PAYMENT = "awaiting_payment"
    PROCESSING = "processing"
    AUTHENTICATION_REQUIRED = "authentication_required"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    PAID = "paid"
    DECLINED = "declined"
    FAILED = "failed"


class PaymentRecoveryActionEnum(StrEnum):
    OPEN_PAYMENT = "open_payment"
    OPEN_INVOICE = "open_invoice"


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
    RU_LLC = "ru_llc"
    RU_IP = "ru_ip"
    RU_JSC = "ru_jsc"
    RU_NONPROFIT = "ru_nonprofit"
    BY_LLC = "by_llc"
    BY_IP = "by_ip"
    BY_UNITARY = "by_unitary"
    KZ_LLP = "kz_llp"
    KZ_IP = "kz_ip"
    KZ_JSC = "kz_jsc"


class TaxIdKindEnum(StrEnum):
    INN_RU_ORG = "inn_ru_org"
    INN_RU_IP = "inn_ru_ip"
    UNP_BY = "unp_by"
    BIN_KZ = "bin_kz"
    IIN_KZ = "iin_kz"


class LegalEntityProfileStatusEnum(StrEnum):
    DRAFT = "draft"
    INVOICE_REQUESTED = "invoice_requested"
    INVOICED = "invoiced"
    PAID = "paid"


class BalanceReasonEnum(StrEnum):
    TOPUP = "topup"
    PLAN_CHANGE_CHARGE = "plan_change_charge"
    PLAN_CHANGE_CREDIT = "plan_change_credit"
    PLAN_CHANGE_REFUND = "plan_change_refund"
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
    TRANSCRIPT_RECOVERY = "transcript_recovery"
    TELEPHONY_VOICE = "telephony_voice"
    TELEPHONY_TRANSFER = "telephony_transfer"
    TELEPHONY_MARKING = "telephony_marking"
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
    SPEECH_RECOGNITION = "speech_recognition"


REVENUE_COST_CATEGORIES = frozenset({CostCategoryEnum.CUSTOMER_CALL_CHARGE})
VENDOR_SPEND_CATEGORIES = frozenset(
    {
        CostCategoryEnum.REALTIME_TOKENS,
        CostCategoryEnum.CONTROL_PLANE,
        CostCategoryEnum.POST_CALL_ANALYSIS,
        CostCategoryEnum.FRAUD_DETECTION,
        CostCategoryEnum.TIME_PARSING,
        CostCategoryEnum.HANDOVER_TRANSCRIPTION,
        CostCategoryEnum.TRANSCRIPT_RECOVERY,
        CostCategoryEnum.TELEPHONY_VOICE,
        CostCategoryEnum.TELEPHONY_TRANSFER,
        CostCategoryEnum.TELEPHONY_MARKING,
        CostCategoryEnum.TELEPHONY_SMS,
        CostCategoryEnum.PHONE_NUMBER_RENTAL,
        CostCategoryEnum.PLAYGROUND,
        CostCategoryEnum.SELF_LEARNING,
        CostCategoryEnum.SELF_LEARNING_DEDUP,
        CostCategoryEnum.CALL_LABELING,
        CostCategoryEnum.KB_RETRIEVAL,
        CostCategoryEnum.TOOL_SELECTION,
        CostCategoryEnum.SPEECH_SYNTHESIS,
        CostCategoryEnum.SPEECH_RECOGNITION,
    }
)


class PlanChangeDirectionEnum(StrEnum):
    UPGRADE = "upgrade"
    DOWNGRADE = "downgrade"
    NO_CHANGE = "no_change"
