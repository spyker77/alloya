from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from src.enums.common import CurrencyEnum
from src.enums.live import LiveMessageTypeEnum, WhisperDeliveryStatusEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, MessageKindEnum, SentimentEnum, SpeakerEnum
from src.schemas.call import ActionOutcome, CallResponse, LiveCallData, MoodPointResponse
from src.utils.time_utils import utcnow_iso

WIRE_PAYLOAD_CONFIG = ConfigDict(json_schema_serialization_defaults_required=True)


class BaseLiveEvent(BaseModel):
    model_config = WIRE_PAYLOAD_CONFIG

    type: LiveMessageTypeEnum
    timestamp: str = Field(default_factory=utcnow_iso)


class LiveCallStartedData(BaseModel):
    model_config = WIRE_PAYLOAD_CONFIG

    called_number: str
    outgoing_number: str | None = None
    direction: CallDirectionEnum
    assistant_id: str | None = None
    started_at: str | None = None
    status: CallStatusEnum | None = None
    messages: "list[LiveTranscriptMessage]" = Field(default_factory=list)


class LiveCallStartedEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.CALL_STARTED] = LiveMessageTypeEnum.CALL_STARTED
    call_id: str
    data: LiveCallStartedData


class LiveCallEndedData(BaseModel):
    model_config = WIRE_PAYLOAD_CONFIG

    status: CallStatusEnum
    duration: int | None = None
    billed_cost: int | None = None
    currency: CurrencyEnum | None = None
    messages_count: int | None = None
    sentiment: SentimentEnum | None = None
    summary: str | None = None
    sentiment_score: float | None = None
    mood_curve: list[MoodPointResponse] | None = None
    outcome: str | None = None
    recording_peaks: list[float] | None = None
    recording_duration: float | None = None
    error: str | None = None


class LiveCallEndedEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.CALL_ENDED] = LiveMessageTypeEnum.CALL_ENDED
    call_id: str
    data: LiveCallEndedData


class LiveCallStatusUpdateData(BaseModel):
    model_config = WIRE_PAYLOAD_CONFIG

    billed_cost: int | None = None
    currency: CurrencyEnum | None = None


class LiveCallStatusUpdateEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.CALL_STATUS_UPDATE] = LiveMessageTypeEnum.CALL_STATUS_UPDATE
    call_id: str
    data: LiveCallStatusUpdateData


class LiveTranscriptMessage(BaseModel):
    model_config = WIRE_PAYLOAD_CONFIG

    speaker: SpeakerEnum
    kind: MessageKindEnum = MessageKindEnum.SPEECH
    message: str
    interrupted: bool = False
    sequence: int | None = Field(default=None, ge=0)
    audio_offset_ms: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    action_outcome: ActionOutcome | None = None
    replaces_open_turn: bool = False


class LiveTranscriptUpdateEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.TRANSCRIPT_UPDATE] = LiveMessageTypeEnum.TRANSCRIPT_UPDATE
    call_id: str
    message: LiveTranscriptMessage


class DemoTranscriptMessage(BaseModel):
    model_config = ConfigDict(from_attributes=True, json_schema_serialization_defaults_required=True)

    speaker: SpeakerEnum
    kind: MessageKindEnum
    message: str = Field(validation_alias=AliasChoices("message", "content"))
    interrupted: bool = False
    sequence: int = Field(ge=0)
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DemoCallData(BaseModel):
    model_config = ConfigDict(from_attributes=True, json_schema_serialization_defaults_required=True)

    status: CallStatusEnum
    duration: int | None = None
    summary: str | None = None
    sentiment: SentimentEnum | None = None
    sentiment_score: float | None = None
    mood_curve: list[MoodPointResponse] | None = None


class DemoCallSnapshotData(DemoCallData):
    messages: list[DemoTranscriptMessage]


class DemoCallSnapshotEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.CALL_SNAPSHOT] = LiveMessageTypeEnum.CALL_SNAPSHOT
    call_id: str
    call: DemoCallSnapshotData
    found: bool = True


class LiveWhisperRequest(BaseModel):
    request_id: UUID
    text: str = Field(min_length=1, max_length=500)


class LiveWhisperResponse(BaseModel):
    request_id: UUID
    status: WhisperDeliveryStatusEnum


class LiveWhisperAvailabilityResponse(BaseModel):
    available: bool


class LiveWhisperAvailabilityEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.WHISPER_AVAILABILITY] = LiveMessageTypeEnum.WHISPER_AVAILABILITY
    call_id: str
    available: bool


class WhisperCommand(BaseModel):
    request_id: UUID
    workspace_id: UUID
    text: str | None = Field(min_length=1, max_length=500)


class WhisperReply(BaseModel):
    request_id: UUID
    available: bool
    status: WhisperDeliveryStatusEnum | None = None


class LiveDocumentReadyEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.DOCUMENT_READY] = LiveMessageTypeEnum.DOCUMENT_READY
    document_id: str
    filename: str


class LiveDocumentFailedEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.DOCUMENT_FAILED] = LiveMessageTypeEnum.DOCUMENT_FAILED
    document_id: str
    filename: str
    error: str


class LivePhoneStatusChangedEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.PHONE_STATUS_CHANGED] = LiveMessageTypeEnum.PHONE_STATUS_CHANGED
    phone_id: str
    status: str


class LiveActiveCallsEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.ACTIVE_CALLS] = LiveMessageTypeEnum.ACTIVE_CALLS
    calls: list[LiveCallData] = Field(default_factory=list)


class LivePongEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.PONG] = LiveMessageTypeEnum.PONG


class LiveCallSnapshotEvent(BaseLiveEvent):
    type: Literal[LiveMessageTypeEnum.CALL_SNAPSHOT] = LiveMessageTypeEnum.CALL_SNAPSHOT
    call_id: str
    call: CallResponse | None
    found: bool


def live_event_models() -> list[type[BaseLiveEvent]]:
    found: list[type[BaseLiveEvent]] = []
    pending = list(BaseLiveEvent.__subclasses__())
    while pending:
        model = pending.pop(0)
        found.append(model)
        pending.extend(model.__subclasses__())
    return sorted(found, key=lambda model: model.__name__)
