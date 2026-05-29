from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.ai.models import MODEL_REGISTRY
from src.enums.assistant import (
    VOICE_AMPLUA_COMPATIBILITY,
    AgentRoleEnum,
    BuiltinToolEnum,
    FirstMessageModeEnum,
    VadModeEnum,
    VoiceEnum,
    YandexAmpluaEnum,
    YandexVoiceEnum,
)
from src.enums.common import LanguageEnum
from src.enums.telephony import VoicemailActionEnum
from src.schemas.dial import E164_PATTERN
from src.schemas.knowledge import KnowledgeDocumentResponse


def _validate_voice_amplua(voice: VoiceEnum | str, amplua: YandexAmpluaEnum | str) -> None:
    try:
        voice_enum = YandexVoiceEnum(voice)
    except ValueError:
        return  # non-Yandex voice — amplua is irrelevant
    allowed = VOICE_AMPLUA_COMPATIBILITY[voice_enum]
    amplua_enum = YandexAmpluaEnum(amplua)
    if amplua_enum not in allowed:
        allowed_list = ", ".join(sorted(a.value for a in allowed))
        raise ValueError(
            f"Амплуа «{amplua_enum.value}» не поддерживается голосом «{voice_enum.value}». "
            f"Доступные амплуа: {allowed_list}."
        )


class AssistantCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    system_prompt: str = Field(..., min_length=10, description="Instructions for the AI assistant")
    description: str | None = Field(None, max_length=1000)
    language: LanguageEnum = Field(..., description="Language for the assistant")
    voice: VoiceEnum = Field(..., description="Voice for the realtime model")
    amplua: YandexAmpluaEnum = Field(
        default=YandexAmpluaEnum.NEUTRAL,
        description="Yandex voice persona (амплуа); must be compatible with the selected voice.",
    )
    llm_model: str = Field(..., description="Realtime model identifier from the model registry")
    vad_mode: VadModeEnum = Field(
        default=VadModeEnum.MEDIUM,
        description="Turn detection responsiveness: low (patient), medium (balanced), high (responsive)",
    )
    silence_timeout_seconds: int = Field(default=30, ge=5, le=120, description="Hang up after X seconds of silence")
    max_duration_seconds: int = Field(default=300, ge=30, le=3600, description="Max call duration in seconds")
    first_message: str | None = Field(None, description="AI speaks first with this message")
    first_message_mode: FirstMessageModeEnum = Field(
        ...,
        description="Who speaks first: user-speaks-first or assistant-speaks-first",
    )
    tools: list[dict] = Field(default_factory=list, description="Custom tool definitions")
    enabled_builtin_tools: list[BuiltinToolEnum] = Field(default_factory=list, description="Built-in tools to enable")
    voicemail_detection: bool = Field(default=False, description="Enable answering machine detection")
    voicemail_action: VoicemailActionEnum = Field(
        default=VoicemailActionEnum.HANGUP,
        description="Action when voicemail is detected",
    )
    voicemail_message: str | None = Field(None, max_length=500, description="Message to leave on voicemail")
    recording_enabled: bool = Field(..., description="Enable call recording")
    recording_consent_message: str | None = Field(
        None,
        max_length=500,
        description="Consent message played before the call is recorded",
    )
    role_type: AgentRoleEnum = Field(default=AgentRoleEnum.CUSTOM, description="The role/type of this agent")
    transcript_email_recipients: list[str] = Field(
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
    auto_retry_enabled: bool = Field(
        default=False,
        description="Automatically retry calls that end with no_answer/busy/voicemail",
    )
    auto_retry_max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Maximum retry attempts for auto-retry",
    )
    auto_retry_delay_minutes: int = Field(
        default=60,
        ge=1,
        le=1440,
        description="Delay in minutes between retry attempts",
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

    @field_validator("llm_model")
    @classmethod
    def reject_deprecated_model(cls, v: str) -> str:
        if v not in MODEL_REGISTRY:
            raise ValueError(
                f"Unknown model '{v}'. Available: {[m for m, s in MODEL_REGISTRY.items() if not s.deprecated]}"
            )
        if MODEL_REGISTRY[v].deprecated:
            raise ValueError(
                f"Model '{v}' is deprecated and cannot be used for new or updated assistants. "
                f"Use one of: {[m for m, s in MODEL_REGISTRY.items() if not s.deprecated and s.voices]}"
            )
        return v

    @model_validator(mode="after")
    def require_consent_message_when_recording(self) -> Self:
        if self.recording_enabled and not self.recording_consent_message:
            raise ValueError(
                "recording_consent_message is required when recording is enabled. "
                "Callers must be informed that the call is being recorded."
            )
        return self

    @model_validator(mode="after")
    def require_first_message_when_assistant_speaks_first(self) -> Self:
        if self.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and not self.first_message:
            raise ValueError(
                "first_message is required when first_message_mode is 'assistant-speaks-first'. "
                "The assistant needs a greeting to start the conversation."
            )
        return self

    @model_validator(mode="after")
    def require_voice_amplua_compatible(self) -> Self:
        _validate_voice_amplua(self.voice, self.amplua)
        return self


class AssistantUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    system_prompt: str | None = None
    language: LanguageEnum | None = None
    voice: VoiceEnum | None = None
    amplua: YandexAmpluaEnum | None = None
    llm_model: str | None = None
    vad_mode: VadModeEnum | None = None
    silence_timeout_seconds: int | None = Field(None, ge=5, le=120)
    max_duration_seconds: int | None = Field(None, ge=30, le=3600)
    first_message: str | None = None
    first_message_mode: FirstMessageModeEnum | None = None
    tools: list[dict] | None = None
    enabled_builtin_tools: list[BuiltinToolEnum] | None = None
    voicemail_detection: bool | None = None
    voicemail_action: VoicemailActionEnum | None = None
    voicemail_message: str | None = None
    recording_enabled: bool | None = None
    recording_consent_message: str | None = None
    role_type: AgentRoleEnum | None = None
    transcript_email_recipients: list[str] | None = None
    forward_phone_number: str | None = Field(None, min_length=8, max_length=16, pattern=E164_PATTERN)
    knowledge_document_ids: list[UUID] | None = None
    auto_retry_enabled: bool | None = None
    auto_retry_max_attempts: int | None = Field(None, ge=1, le=10)
    auto_retry_delay_minutes: int | None = Field(None, ge=1, le=1440)
    self_improve_enabled: bool | None = None
    enabled_integration_connection_ids: list[UUID] | None = None

    @field_validator("llm_model")
    @classmethod
    def reject_deprecated_model(cls, v: str | None) -> str | None:
        if v is None:
            return v

        if v not in MODEL_REGISTRY:
            raise ValueError(
                f"Unknown model '{v}'. Available: {[m for m, s in MODEL_REGISTRY.items() if not s.deprecated]}"
            )
        if MODEL_REGISTRY[v].deprecated:
            raise ValueError(
                f"Model '{v}' is deprecated and cannot be used for new or updated assistants. "
                f"Use one of: {[m for m, s in MODEL_REGISTRY.items() if not s.deprecated and s.voices]}"
            )
        return v

    @model_validator(mode="after")
    def require_consent_message_when_recording(self) -> Self:
        if self.recording_enabled is True and not self.recording_consent_message:
            raise ValueError(
                "recording_consent_message is required when recording is enabled. "
                "Callers must be informed that the call is being recorded."
            )
        return self

    @model_validator(mode="after")
    def require_first_message_when_assistant_speaks_first(self) -> Self:
        if self.first_message_mode == FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST and not self.first_message:
            raise ValueError(
                "first_message is required when first_message_mode is 'assistant-speaks-first'. "
                "The assistant needs a greeting to start the conversation."
            )
        return self

    @model_validator(mode="after")
    def require_voice_amplua_compatible(self) -> Self:
        if self.voice is not None and self.amplua is not None:
            _validate_voice_amplua(self.voice, self.amplua)
        return self


class AssistantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    system_prompt: str
    language: LanguageEnum
    voice: VoiceEnum
    amplua: YandexAmpluaEnum
    llm_model: str
    vad_mode: VadModeEnum
    silence_timeout_seconds: int
    max_duration_seconds: int
    first_message: str | None
    first_message_mode: FirstMessageModeEnum
    tools: list[dict]
    enabled_builtin_tools: list[BuiltinToolEnum]
    voicemail_detection: bool
    voicemail_action: VoicemailActionEnum
    voicemail_message: str | None
    recording_enabled: bool
    recording_consent_message: str | None
    role_type: AgentRoleEnum
    # No defaults → required in OpenAPI, TS SDK emits `T` not `T | undefined`.
    transcript_email_recipients: list[str]
    forward_phone_number: str | None
    avatar_url: str | None
    knowledge_documents: list[KnowledgeDocumentResponse]
    self_improve_enabled: bool
    enhanced_system_prompt: str | None
    auto_retry_enabled: bool
    auto_retry_max_attempts: int
    auto_retry_delay_minutes: int
    enabled_integration_connection_ids: list[UUID] | None
    created_at: datetime
    updated_at: datetime


class AssistantListResponse(BaseModel):
    items: list[AssistantResponse]
    total: int
    page: int
    page_size: int


class AssistantLeaderboardEntry(BaseModel):
    assistant_id: UUID
    assistant_name: str
    value: float
    formatted_value: str  # human-readable format (e.g., "2м 34с", "87%", "5,00 ₽", "10 звонков")


class AssistantLeaderboardResponse(BaseModel):
    top_performer: AssistantLeaderboardEntry | None = Field(None, description="Assistant with highest success rate")
    fastest_resolver: AssistantLeaderboardEntry | None = Field(
        None, description="Assistant with shortest average call duration"
    )
    most_cost_effective: AssistantLeaderboardEntry | None = Field(
        None, description="Assistant with lowest cost per call"
    )
    busiest: AssistantLeaderboardEntry | None = Field(None, description="Assistant with most calls in the period")
    needs_attention: AssistantLeaderboardEntry | None = Field(
        None, description="Assistant with lowest success rate or high negative sentiment"
    )

    total_assistants: int
    total_calls: int
    period_days: int
