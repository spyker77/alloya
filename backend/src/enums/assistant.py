from enum import StrEnum


class VoiceEngineEnum(StrEnum):
    REALTIME = "realtime"
    CASCADE = "cascade"


class CapabilityIssueEnum(StrEnum):
    UNAVAILABLE = "unavailable"
    UNSUPPORTED_SCHEMA = "unsupported_schema"
    AMBIGUOUS_NAME = "ambiguous_name"
    CONNECTION_LIMIT = "connection_limit"
    CATALOG_LIMIT = "catalog_limit"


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


class YandexVoiceEnum(StrEnum):
    SOFIA = "sofia"
    VERA = "vera"
    VASILY = "vasily"
    SERGEY = "sergey"
    DENIS = "denis"
    IRINA = "irina"


class RetiredYandexVoiceEnum(StrEnum):
    ALENA = "alena"
    ALEXANDER = "alexander"
    ANTON = "anton"
    DASHA = "dasha"
    ERMIL = "ermil"
    JANE = "jane"
    JULIA = "julia"
    KIRILL = "kirill"
    LERA = "lera"
    MARINA = "marina"
    MASHA = "masha"
    OMAZH = "omazh"
    ZAHAR = "zahar"


class VoiceGenderEnum(StrEnum):
    FEMININE = "feminine"
    MASCULINE = "masculine"


VOICE_GENDERS: dict[str, VoiceGenderEnum] = {
    YandexVoiceEnum.SOFIA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.VERA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.VASILY: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.SERGEY: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.DENIS: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.IRINA: VoiceGenderEnum.FEMININE,
    OpenAIVoiceEnum.CORAL: VoiceGenderEnum.FEMININE,
    OpenAIVoiceEnum.SAGE: VoiceGenderEnum.FEMININE,
    OpenAIVoiceEnum.SHIMMER: VoiceGenderEnum.FEMININE,
    OpenAIVoiceEnum.MARIN: VoiceGenderEnum.FEMININE,
    OpenAIVoiceEnum.ALLOY: VoiceGenderEnum.MASCULINE,
    OpenAIVoiceEnum.ASH: VoiceGenderEnum.MASCULINE,
    OpenAIVoiceEnum.BALLAD: VoiceGenderEnum.MASCULINE,
    OpenAIVoiceEnum.ECHO: VoiceGenderEnum.MASCULINE,
    OpenAIVoiceEnum.VERSE: VoiceGenderEnum.MASCULINE,
    OpenAIVoiceEnum.CEDAR: VoiceGenderEnum.MASCULINE,
}
DEFAULT_VOICE_GENDER = VoiceGenderEnum.FEMININE


def voice_gender(voice: str) -> VoiceGenderEnum:
    return VOICE_GENDERS.get(str(voice), DEFAULT_VOICE_GENDER)


FEMININE_YANDEX_VOICES: frozenset[YandexVoiceEnum] = frozenset(
    voice for voice in YandexVoiceEnum if VOICE_GENDERS[voice] is VoiceGenderEnum.FEMININE
)
MASCULINE_YANDEX_VOICES: frozenset[YandexVoiceEnum] = frozenset(
    voice for voice in YandexVoiceEnum if VOICE_GENDERS[voice] is VoiceGenderEnum.MASCULINE
)


class YandexAmpluaEnum(StrEnum):
    NEUTRAL = "neutral"
    CASUAL = "casual"
    SUPPORT = "support"
    SALES = "sales"
    FORMAL = "formal"
    NARRATOR = "narrator"


class RetiredYandexAmpluaEnum(StrEnum):
    GOOD = "good"
    FRIENDLY = "friendly"
    STRICT = "strict"
    EVIL = "evil"
    WHISPER = "whisper"


VOICE_AMPLUA_COMPATIBILITY: dict[YandexVoiceEnum, frozenset[YandexAmpluaEnum]] = {
    YandexVoiceEnum.SOFIA: frozenset({YandexAmpluaEnum.CASUAL, YandexAmpluaEnum.SUPPORT}),
    YandexVoiceEnum.VERA: frozenset({YandexAmpluaEnum.CASUAL, YandexAmpluaEnum.SUPPORT}),
    YandexVoiceEnum.VASILY: frozenset({YandexAmpluaEnum.SUPPORT, YandexAmpluaEnum.SALES}),
    YandexVoiceEnum.SERGEY: frozenset({YandexAmpluaEnum.SUPPORT, YandexAmpluaEnum.SALES}),
    YandexVoiceEnum.DENIS: frozenset(
        {YandexAmpluaEnum.CASUAL, YandexAmpluaEnum.FORMAL, YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.SALES}
    ),
    YandexVoiceEnum.IRINA: frozenset(
        {
            YandexAmpluaEnum.FORMAL,
            YandexAmpluaEnum.SUPPORT,
            YandexAmpluaEnum.NARRATOR,
            YandexAmpluaEnum.SALES,
            YandexAmpluaEnum.NEUTRAL,
        }
    ),
}


def default_amplua_for_voice(voice: YandexVoiceEnum) -> YandexAmpluaEnum:
    allowed = VOICE_AMPLUA_COMPATIBILITY[voice]
    return next(
        amplua
        for amplua in (YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.CASUAL, YandexAmpluaEnum.SUPPORT)
        if amplua in allowed
    )


VoiceEnum = OpenAIVoiceEnum | YandexVoiceEnum


class BuiltinToolEnum(StrEnum):
    TRANSFER = "transfer"


class FirstMessageModeEnum(StrEnum):
    ASSISTANT_SPEAKS_FIRST = "assistant-speaks-first"
    USER_SPEAKS_FIRST = "user-speaks-first"


class AssistantGuidelineStatusEnum(StrEnum):
    ACTIVE = "active"
    REVERTED = "reverted"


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
    YANDEX = "yandex"


class VadEngineEnum(StrEnum):
    SERVER_VAD = "server_vad"
    MANUAL = "manual"


class EndpointReasonEnum(StrEnum):
    MODEL = "model"
    RESCORE = "rescore"
    CAP = "cap"
