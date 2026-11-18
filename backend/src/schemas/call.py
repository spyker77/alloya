from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    computed_field,
    field_validator,
    model_validator,
)

from src.enums.assistant import (
    AgentRoleEnum,
    FirstMessageModeEnum,
    RetiredYandexAmpluaEnum,
    RetiredYandexVoiceEnum,
    VoiceEnum,
    YandexAmpluaEnum,
)
from src.enums.common import CurrencyEnum
from src.enums.integration import IntegrationOutcomeStatusEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallSearchFieldEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    MessageKindEnum,
    SentimentEnum,
    SpeakerEnum,
)

ACTION_RESULT_UNAVAILABLE = "Результат действия недоступен"


def covered_zone(specialty: str | None, description: str | None) -> str | None:
    return specialty or description


class TeammateRef(BaseModel):
    assistant_id: UUID
    name: str
    description: str | None = None
    specialty: str | None = None

    @property
    def covers(self) -> str | None:
        return covered_zone(self.specialty, self.description)


class AssistantConfigSnapshot(BaseModel):
    workspace_id: UUID
    assistant_id: UUID | None = None
    team_id: UUID | None = None
    name: str
    description: str | None = None
    specialty: str | None = None
    raw_system_prompt: str
    voice: VoiceEnum | RetiredYandexVoiceEnum
    amplua: YandexAmpluaEnum | RetiredYandexAmpluaEnum = YandexAmpluaEnum.NEUTRAL
    enabled_builtin_tools: list[str] = Field(default_factory=list)
    first_message_mode: FirstMessageModeEnum = FirstMessageModeEnum.USER_SPEAKS_FIRST
    first_message: str | None = None
    recording_enabled: bool = True
    recording_consent_message: str | None = None
    role_type: AgentRoleEnum = AgentRoleEnum.CUSTOM
    transcript_email_recipients: list[str] = Field(default_factory=list)
    forward_phone_number: str | None = None
    self_improve_enabled: bool = False
    enabled_integration_connection_ids: list[UUID] | None = None
    enabled_mcp_connection_ids: list[UUID] | None = None
    teammates: list[TeammateRef] = Field(default_factory=list)


class AssistantConfig(AssistantConfigSnapshot):
    system_prompt: str
    voice: VoiceEnum
    amplua: YandexAmpluaEnum = YandexAmpluaEnum.CASUAL


class CallMessage(BaseModel):
    speaker: SpeakerEnum
    message: str
    time: str


class ActionOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assistant_id: UUID | None
    assistant_name: str = Field(min_length=1, max_length=255)
    tool_name: str = Field(min_length=1, max_length=128)
    outcome: IntegrationOutcomeStatusEnum
    summary: str = Field(min_length=1, max_length=500)


def public_action_outcome(value: object) -> ActionOutcome | None:
    if isinstance(value, ActionOutcome):
        return value
    if not isinstance(value, dict):
        return None
    try:
        return ActionOutcome.model_validate({name: value.get(name) for name in ActionOutcome.model_fields})
    except ValidationError:
        return None


class LiveCallMessage(BaseModel):
    speaker: SpeakerEnum
    kind: MessageKindEnum = MessageKindEnum.SPEECH
    message: str
    interrupted: bool = False
    sequence: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime
    audio_offset_ms: int | None = None
    action_outcome: ActionOutcome | None = None


class LiveCallData(BaseModel):
    call_id: str
    workspace_id: str
    called_number: str
    outgoing_number: str
    direction: CallDirectionEnum
    assistant_id: str | None
    started_at: str
    status: str
    messages: list[LiveCallMessage]


class MoodPointResponse(BaseModel):
    score: float
    caller_turn_index: int


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    speaker: SpeakerEnum
    kind: MessageKindEnum
    content: str
    interrupted: bool = False
    sequence: int
    created_at: datetime
    updated_at: datetime
    audio_offset_ms: int | None
    action_outcome: ActionOutcome | None = None

    @field_validator("action_outcome", mode="before")
    @classmethod
    def public_receipt(cls, value: object) -> ActionOutcome | None:
        return public_action_outcome(value)

    @model_validator(mode="after")
    def public_action_text(self) -> Self:
        if self.kind is MessageKindEnum.ACTION:
            self.content = self.action_outcome.summary if self.action_outcome is not None else ACTION_RESULT_UNAVAILABLE
        return self


class CallStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: CallStatusEnum
    direction: CallDirectionEnum
    called_number: str
    outgoing_number: str
    started_at: datetime | None
    ended_at: datetime | None
    end_call_reason: EndCallReasonEnum | None
    duration: int | None
    billed_cost: int | None
    messages: list[MessageResponse]
    error: str | None
    created_at: datetime
    updated_at: datetime


class QueueStatus(BaseModel):
    total_calls: int
    queued: int
    processing: int
    completed: int
    error: int
    active_calls: list[UUID]


class TransferResponse(BaseModel):
    at_ms: int | None
    operator_seconds: int


class LatencyResponse(BaseModel):
    median_ms: float
    avg_ms: float
    min_ms: float
    max_ms: float
    turn_count: int


class ConfigSegmentResponse(BaseModel):
    assistant_id: UUID | None = None
    name: str | None = None
    config: AssistantConfigSnapshot | None = None
    at: datetime | None = None
    reason: str | None = None
    confidence: float | None = None


class ExtractedData(BaseModel):
    appointment_time: str | None = Field(
        default=None,
        max_length=120,
        description="Время желаемого или существующего приёма — дословно из разговора, не доказательство новой записи",
    )
    appointment_type: str | None = Field(
        default=None,
        max_length=120,
        description="Вид желаемого или существующего приёма — дословно из разговора, не доказательство новой записи",
    )
    email: str | None = Field(default=None, max_length=254, description="Почта, названная в разговоре")
    promised_payment_amount: str | None = Field(
        default=None,
        max_length=60,
        description="Сумма, которую собеседник сам обещал оплатить — его словами, не предложение ассистента или сотрудника",
    )
    callback_time: str | None = Field(
        default=None,
        max_length=120,
        description="Когда собеседник хотел бы получить перезвон — его последними словами о желаемом времени",
    )
    scheduled_callback_at: AwareDatetime | None = Field(
        default=None,
        description="Время перезвона, назначенного платформой к концу разговора",
    )


class CallResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    direction: CallDirectionEnum
    called_number: str
    outgoing_number: str
    status: CallStatusEnum
    call_sid: str | None
    scheduled_at: datetime | None
    started_at: datetime | None
    ended_at: datetime | None
    end_call_reason: EndCallReasonEnum | None
    summary: str | None
    sentiment: SentimentEnum | None
    sentiment_score: float | None
    mood_curve: list[MoodPointResponse] | None
    outcome: CallOutcomeEnum | None
    outcome_summary: str | None
    outcome_extracted_data: dict | None
    recording_peaks: list[float] | None
    recording_duration: float | None
    duration: int
    billed_cost: int | None
    currency: CurrencyEnum
    cost_details: dict | None = Field(default=None, exclude=True)
    messages: list[MessageResponse]
    error: str | None
    assistant_id: UUID | None
    team_id: UUID | None
    assistant_config: AssistantConfigSnapshot | None
    assistant_config_history: list[ConfigSegmentResponse] | None
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def transfer(self) -> TransferResponse | None:
        leg = (self.cost_details or {}).get("transfer_leg")
        if not isinstance(leg, dict):
            return None
        at_ms = leg.get("at_ms")
        if not isinstance(at_ms, int) or not 0 <= at_ms <= (self.recording_duration or 0) * 1000:
            at_ms = None
        return TransferResponse(at_ms=at_ms, operator_seconds=leg.get("seconds") or 0)

    @computed_field
    @property
    def latency(self) -> LatencyResponse | None:
        if not self.cost_details:
            return None
        tl = self.cost_details.get("turn_latency")
        if not tl:
            return None
        felt = tl.get("felt")
        if not felt or not felt.get("values_ms"):
            return None
        return LatencyResponse(
            median_ms=felt["median"],
            avg_ms=felt["mean"],
            min_ms=felt["min"],
            max_ms=felt["max"],
            turn_count=len(felt["values_ms"]),
        )


class CallMatch(BaseModel):
    field: CallSearchFieldEnum
    snippet: str | None = None
    audio_offset_ms: int | None = None


class CallSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    direction: CallDirectionEnum
    called_number: str
    outgoing_number: str
    status: CallStatusEnum
    call_sid: str | None
    sentiment: SentimentEnum | None
    sentiment_score: float | None
    outcome: CallOutcomeEnum | None
    duration: int
    billed_cost: int | None
    currency: CurrencyEnum
    scheduled_at: datetime | None
    started_at: datetime | None
    ended_at: datetime | None
    assistant_id: UUID | None
    team_id: UUID | None
    created_at: datetime
    updated_at: datetime
    end_call_reason: EndCallReasonEnum | None
    outcome_summary: str | None
    outcome_extracted_data: dict | None
    client_reference: str | None
    campaign_id: UUID | None
    parent_call_id: UUID | None
    assistant_config: dict | None = Field(default=None, exclude=True)
    match: CallMatch | None = None

    @computed_field
    @property
    def assistant_name(self) -> str | None:
        return (self.assistant_config or {}).get("name")


class CallListResponse(BaseModel):
    items: list[CallSummaryResponse]
    total: int
    page: int
    page_size: int


class RecordingResponse(BaseModel):
    url: str


class HangupResponse(BaseModel):
    status: CallStatusEnum
    call_sid: str
    provider_terminated: bool
