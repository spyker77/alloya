from enum import StrEnum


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
    MARINA = "marina"
    DASHA = "dasha"
    ALENA = "alena"
    JANE = "jane"
    JULIA = "julia"
    LERA = "lera"
    MASHA = "masha"
    OMAZH = "omazh"
    ERMIL = "ermil"
    ZAHAR = "zahar"
    ALEXANDER = "alexander"
    KIRILL = "kirill"
    ANTON = "anton"


class VoiceGenderEnum(StrEnum):
    FEMININE = "feminine"
    MASCULINE = "masculine"


VOICE_GENDERS: dict[str, VoiceGenderEnum] = {
    YandexVoiceEnum.MARINA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.DASHA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.ALENA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.JANE: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.JULIA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.LERA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.MASHA: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.OMAZH: VoiceGenderEnum.FEMININE,
    YandexVoiceEnum.ERMIL: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.ZAHAR: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.ALEXANDER: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.KIRILL: VoiceGenderEnum.MASCULINE,
    YandexVoiceEnum.ANTON: VoiceGenderEnum.MASCULINE,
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
    GOOD = "good"
    FRIENDLY = "friendly"
    STRICT = "strict"
    EVIL = "evil"
    WHISPER = "whisper"


VOICE_AMPLUA_COMPATIBILITY: dict[YandexVoiceEnum, frozenset[YandexAmpluaEnum]] = {
    YandexVoiceEnum.MARINA: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.WHISPER, YandexAmpluaEnum.FRIENDLY}),
    YandexVoiceEnum.DASHA: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD, YandexAmpluaEnum.FRIENDLY}),
    YandexVoiceEnum.ALENA: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD}),
    YandexVoiceEnum.JANE: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD, YandexAmpluaEnum.EVIL}),
    YandexVoiceEnum.JULIA: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.STRICT}),
    YandexVoiceEnum.LERA: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.FRIENDLY}),
    YandexVoiceEnum.MASHA: frozenset({YandexAmpluaEnum.GOOD, YandexAmpluaEnum.STRICT, YandexAmpluaEnum.FRIENDLY}),
    YandexVoiceEnum.OMAZH: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.EVIL}),
    YandexVoiceEnum.ERMIL: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD}),
    YandexVoiceEnum.ZAHAR: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD}),
    YandexVoiceEnum.ALEXANDER: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD}),
    YandexVoiceEnum.KIRILL: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.STRICT, YandexAmpluaEnum.GOOD}),
    YandexVoiceEnum.ANTON: frozenset({YandexAmpluaEnum.NEUTRAL, YandexAmpluaEnum.GOOD}),
}


def default_amplua_for_voice(voice: YandexVoiceEnum) -> YandexAmpluaEnum:
    allowed = VOICE_AMPLUA_COMPATIBILITY[voice]
    return YandexAmpluaEnum.NEUTRAL if YandexAmpluaEnum.NEUTRAL in allowed else next(iter(allowed))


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
