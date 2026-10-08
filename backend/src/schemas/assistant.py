from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, model_validator

from src.enums.assistant import (
    VOICE_AMPLUA_COMPATIBILITY,
    AgentRoleEnum,
    AssistantGuidelineStatusEnum,
    BuiltinToolEnum,
    CapabilityIssueEnum,
    FirstMessageModeEnum,
    VoiceEnum,
    YandexAmpluaEnum,
    YandexVoiceEnum,
)
from src.enums.telephony import ExcerptSpeakerEnum
from src.schemas.knowledge import KnowledgeDocumentResponse
from src.security.phone import E164_PATTERN


class AssistantConfigurationError(ValueError):
    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class ToolCapability(BaseModel):
    name: str
    description: str
    writes_external: bool | None


class CapabilityIssue(BaseModel):
    source: str
    reason: CapabilityIssueEnum


class AssistantCapabilities(BaseModel):
    tools: list[ToolCapability]
    issues: list[CapabilityIssue]
    catalog_bytes: int
    max_catalog_bytes: int
    max_tools: int
    max_concurrent_calls: int
    max_attempts_per_call: int
    max_writes_per_call: int
    max_unclassified_calls_per_call: int


def validate_recording_consent(recording_enabled: bool, recording_consent_message: str | None) -> None:
    if recording_enabled and not recording_consent_message:
        raise AssistantConfigurationError(
            "Укажите текст предупреждения о записи — без него нельзя включить запись разговора. "
            "Собеседника обязательно предупреждают, что разговор записывается"
        )


def validate_first_message(first_message_mode: FirstMessageModeEnum, first_message: str | None) -> None:
    if first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and not first_message:
        raise AssistantConfigurationError(
            "Укажите первую реплику — без неё ассистент не сможет заговорить первым. "
            "Выберите другой режим начала разговора или задайте приветствие"
        )


def validate_forward_number(enabled_builtin_tools: list[BuiltinToolEnum], forward_phone_number: str | None) -> None:
    if BuiltinToolEnum.TRANSFER in enabled_builtin_tools and not forward_phone_number:
        raise AssistantConfigurationError(
            "Укажите номер для перевода — без него нельзя включить перевод на человека. "
            "Иначе ассистент объявит перевод, который не сможет выполнить"
        )


def can_transfer_to_human(
    enabled_builtin_tools: Sequence[BuiltinToolEnum | str],
    forward_phone_number: str | None,
) -> bool:
    return BuiltinToolEnum.TRANSFER in enabled_builtin_tools and bool(forward_phone_number)


def validate_voice_serves_the_deployed_model(voice: VoiceEnum | str) -> None:
    served = tuple(YandexVoiceEnum)
    if str(voice) in served:
        return
    raise AssistantConfigurationError(
        f"Голос «{voice}» недоступен для текущей модели. Доступные голоса: {', '.join(sorted(served))}"
    )


def validate_voice_amplua(voice: VoiceEnum | str, amplua: YandexAmpluaEnum | str) -> None:
    try:
        voice_enum = YandexVoiceEnum(voice)
    except ValueError:
        return
    allowed = VOICE_AMPLUA_COMPATIBILITY[voice_enum]
    amplua_enum = YandexAmpluaEnum(amplua)
    if amplua_enum not in allowed:
        raise AssistantConfigurationError("Выбранное амплуа не поддерживается этим голосом. Выберите другое амплуа")


def _drop_retired_builtin_tools(value: Any) -> Any:
    if isinstance(value, list):
        known = {tool.value for tool in BuiltinToolEnum}
        return [item for item in value if item in known]
    return value


StoredBuiltinTools = Annotated[list[BuiltinToolEnum], BeforeValidator(_drop_retired_builtin_tools)]
MAX_TRANSCRIPT_EMAIL_RECIPIENTS = 200
TranscriptEmailRecipients = Annotated[
    list[EmailStr],
    Field(max_length=MAX_TRANSCRIPT_EMAIL_RECIPIENTS),
    AfterValidator(lambda recipients: list(dict.fromkeys(recipients))),
]


class AssistantCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    system_prompt: str = Field(..., min_length=10, description="Instructions for the AI assistant")
    description: str | None = Field(None, max_length=1000)
    voice: VoiceEnum = Field(..., description="Voice for the realtime model")
    amplua: YandexAmpluaEnum = Field(
        default=YandexAmpluaEnum.CASUAL,
        description="Yandex voice persona (амплуа); must be compatible with the selected voice.",
    )
    first_message: str | None = Field(None, description="AI speaks first with this message")
    first_message_mode: FirstMessageModeEnum = Field(
        ...,
        description="Who speaks first: user-speaks-first or assistant-speaks-first",
    )
    enabled_builtin_tools: list[BuiltinToolEnum] = Field(default_factory=list, description="Built-in tools to enable")
    recording_enabled: bool = Field(..., description="Enable call recording")
    recording_consent_message: str | None = Field(
        None,
        max_length=500,
        description="Consent message played before the call is recorded",
    )
    role_type: AgentRoleEnum = Field(default=AgentRoleEnum.CUSTOM, description="The role/type of this agent")
    transcript_email_recipients: TranscriptEmailRecipients = Field(
        default_factory=list, description="Email addresses to receive call transcript"
    )
    forward_phone_number: str | None = Field(
        None,
        min_length=8,
        max_length=16,
        pattern=E164_PATTERN,
        description="Phone number to forward calls to",
    )
    knowledge_document_ids: list[UUID] | None = Field(
        None,
        description="IDs of knowledge documents this assistant can access",
    )
    self_improve_enabled: bool = Field(
        default=False,
        description="Enable automatic self-improvement from post-call reflection (disabled by default)",
    )
    enabled_integration_connection_ids: list[UUID] | None = Field(
        None,
        description=(
            "Allowlist of IntegrationConnection ids the assistant may invoke. "
            "None = every ACTIVE workspace connection is fair game; "
            "[] explicitly denies all integrations."
        ),
    )
    enabled_mcp_connection_ids: list[UUID] | None = Field(
        None,
        description=(
            "Allowlist of McpConnection ids the assistant may invoke. "
            "None = every ACTIVE workspace MCP server is fair game; [] denies all."
        ),
    )

    @model_validator(mode="after")
    def require_cross_field_invariants(self) -> Self:
        validate_recording_consent(self.recording_enabled, self.recording_consent_message)
        validate_first_message(self.first_message_mode, self.first_message)
        validate_forward_number(self.enabled_builtin_tools, self.forward_phone_number)
        return self

    @model_validator(mode="after")
    def require_voice_amplua_compatible(self) -> Self:
        validate_voice_serves_the_deployed_model(self.voice)
        validate_voice_amplua(self.voice, self.amplua)
        return self


class AssistantUpdate(BaseModel):
    name: str = None
    description: str | None = None
    system_prompt: str = None
    voice: VoiceEnum = None
    amplua: YandexAmpluaEnum = None
    first_message: str | None = None
    first_message_mode: FirstMessageModeEnum = None
    enabled_builtin_tools: list[BuiltinToolEnum] = None
    recording_enabled: bool = None
    recording_consent_message: str | None = None
    role_type: AgentRoleEnum = None
    transcript_email_recipients: TranscriptEmailRecipients = None
    forward_phone_number: str | None = Field(None, min_length=8, max_length=16, pattern=E164_PATTERN)
    knowledge_document_ids: list[UUID] | None = None
    self_improve_enabled: bool = None
    enabled_integration_connection_ids: list[UUID] | None = None
    enabled_mcp_connection_ids: list[UUID] | None = None


class AssistantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    system_prompt: str
    voice: VoiceEnum
    amplua: YandexAmpluaEnum
    first_message: str | None
    first_message_mode: FirstMessageModeEnum
    enabled_builtin_tools: StoredBuiltinTools
    recording_enabled: bool
    recording_consent_message: str | None
    role_type: AgentRoleEnum
    transcript_email_recipients: list[str]
    forward_phone_number: str | None
    avatar_url: str | None
    team_id: UUID | None
    knowledge_documents: list[KnowledgeDocumentResponse]
    self_improve_enabled: bool
    enhanced_system_prompt: str | None
    enabled_integration_connection_ids: list[UUID] | None
    enabled_mcp_connection_ids: list[UUID] | None
    created_at: datetime
    updated_at: datetime


class AssistantListResponse(BaseModel):
    items: list[AssistantResponse]
    total: int
    page: int
    page_size: int


class GuidelineExcerptResponse(BaseModel):
    speaker: ExcerptSpeakerEnum
    text: str


class AssistantGuidelineResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    guideline: str
    reason: str
    excerpt_turns: list[GuidelineExcerptResponse]
    status: AssistantGuidelineStatusEnum
    source_call_id: UUID | None
    created_at: datetime
    updated_at: datetime


class AssistantGuidelineStatusUpdate(BaseModel):
    status: AssistantGuidelineStatusEnum = Field(
        ...,
        description="ACTIVE returns the rule to the assistant instructions; REVERTED takes it out.",
    )


class AssistantGuidelineStatusCounts(BaseModel):
    active: int
    reverted: int


class AssistantGuidelineListResponse(BaseModel):
    items: list[AssistantGuidelineResponse]
    total: int
    page: int
    page_size: int
    counts: AssistantGuidelineStatusCounts


class AssistantLeaderboardEntry(BaseModel):
    assistant_id: UUID
    assistant_name: str
    value: float
    formatted_value: str


class AssistantLeaderboardResponse(BaseModel):
    top_performer: AssistantLeaderboardEntry | None = Field(None, description="Assistant with highest success rate")
    fastest_resolver: AssistantLeaderboardEntry | None = Field(
        None,
        description="Assistant with shortest average call duration",
    )
    most_cost_effective: AssistantLeaderboardEntry | None = Field(
        None,
        description="Assistant with lowest cost per call",
    )
    busiest: AssistantLeaderboardEntry | None = Field(None, description="Assistant with most calls in the period")
    needs_attention: AssistantLeaderboardEntry | None = Field(
        None,
        description="Assistant with lowest success rate or high negative sentiment",
    )

    total_assistants: int
    total_calls: int
    period_days: int
