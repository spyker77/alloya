from enum import StrEnum


class OpenAIVoiceEnum(StrEnum):
    ALLOY = "alloy"
    ASH = "ash"
    BALLAD = "ballad"
    CORAL = "coral"
    ECHO = "echo"
    SAGE = "sage"
    SHIMMER = "shimmer"
    VERSE = "verse"
    MARIN = "marin"
    CEDAR = "cedar"


class GeminiVoiceEnum(StrEnum):
    AOEDE = "Aoede"
    CHARON = "Charon"
    FENRIR = "Fenrir"
    KORE = "Kore"
    LEDA = "Leda"
    ORUS = "Orus"
    PUCK = "Puck"
    ZEPHYR = "Zephyr"


class YandexVoiceEnum(StrEnum):
    MARINA = "marina"
    DASHA = "dasha"
    ALENA = "alena"
    JANE = "jane"
    JULIA = "julia"
    LERA = "lera"
    MASHA = "masha"
    OMAZH = "omazh"
    FILIPP = "filipp"
    ERMIL = "ermil"
    ZAHAR = "zahar"
    ALEXANDER = "alexander"
    KIRILL = "kirill"
    ANTON = "anton"


FEMININE_YANDEX_VOICES: frozenset[YandexVoiceEnum] = frozenset(
    {
        YandexVoiceEnum.MARINA,
        YandexVoiceEnum.DASHA,
        YandexVoiceEnum.ALENA,
        YandexVoiceEnum.JANE,
        YandexVoiceEnum.JULIA,
        YandexVoiceEnum.LERA,
        YandexVoiceEnum.MASHA,
        YandexVoiceEnum.OMAZH,
    }
)
MASCULINE_YANDEX_VOICES: frozenset[YandexVoiceEnum] = frozenset(
    {
        YandexVoiceEnum.FILIPP,
        YandexVoiceEnum.ERMIL,
        YandexVoiceEnum.ZAHAR,
        YandexVoiceEnum.ALEXANDER,
        YandexVoiceEnum.KIRILL,
        YandexVoiceEnum.ANTON,
    }
)


VoiceEnum = OpenAIVoiceEnum | GeminiVoiceEnum | YandexVoiceEnum


class VadModeEnum(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class BuiltinToolEnum(StrEnum):
    TRANSFER = "transfer"
    DTMF = "dtmf"
    SMS = "sms"
    SCHEDULE_CALLBACK = "schedule_callback"
    SEND_NOTIFICATION_EMAIL = "send_notification_email"


class FirstMessageModeEnum(StrEnum):
    ASSISTANT_SPEAKS_FIRST = "assistant-speaks-first"
    USER_SPEAKS_FIRST = "user-speaks-first"


class AssistantGuidelineStatusEnum(StrEnum):
    ACTIVE = "active"  # merged into enhanced_system_prompt
    PENDING = "pending"  # produced by reflection agent, not yet promoted (reserved for future approval flows)
    REVERTED = "reverted"  # rolled back; excluded from prompt but kept for audit


class AgentRoleEnum(StrEnum):
    CUSTOM = "custom"
    APPOINTMENT_AGENT = "appointment_agent"
    CONFIRMATION_AGENT = "confirmation_agent"
    QUALIFICATION_AGENT = "qualification_agent"
    REACTIVATION_AGENT = "reactivation_agent"
    REMINDER_AGENT = "reminder_agent"
    SALES_AGENT = "sales_agent"
    SATISFACTION_AGENT = "satisfaction_agent"
    SUPPORT_AGENT = "support_agent"


class ModelProviderEnum(StrEnum):
    OPENAI = "openai"
    GOOGLE = "google"
    AMAZON = "amazon"
    YANDEX = "yandex"
