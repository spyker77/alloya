from pydantic import BaseModel, Field

from src.enums.common import CurrencyEnum
from src.enums.live import LiveMessageTypeEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, SentimentEnum, SpeakerEnum
from src.utils.time_utils import utcnow_iso


class BaseLiveEvent(BaseModel):
    type: LiveMessageTypeEnum
    timestamp: str = Field(default_factory=utcnow_iso)


class LiveCallStartedData(BaseModel):
    called_number: str
    outgoing_number: str | None = None
    direction: CallDirectionEnum
    assistant_id: str | None = None
    started_at: str | None = None
    status: CallStatusEnum | None = None
    messages: "list[LiveTranscriptMessage]" = Field(default_factory=list)


class LiveCallStartedEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.CALL_STARTED
    call_id: str
    data: LiveCallStartedData


class LiveCallEndedData(BaseModel):
    status: CallStatusEnum
    duration: int | None = None
    billed_cost: int | None = None
    currency: CurrencyEnum | None = None
    messages_count: int | None = None
    sentiment: SentimentEnum | None = None
    summary: str | None = None
    sentiment_score: float | None = None
    mood_curve: list[dict] | None = None
    outcome: str | None = None
    recording_peaks: list[float] | None = None
    recording_duration: float | None = None
    error: str | None = None


class LiveCallEndedEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.CALL_ENDED
    call_id: str
    data: LiveCallEndedData


class LiveCallStatusUpdateData(BaseModel):
    billed_cost: int | None = None
    currency: CurrencyEnum | None = None


class LiveCallStatusUpdateEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.CALL_STATUS_UPDATE
    call_id: str
    data: LiveCallStatusUpdateData


class LiveTranscriptMessage(BaseModel):
    speaker: SpeakerEnum
    message: str
    audio_offset_ms: int | None = None


class LiveTranscriptUpdateEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.TRANSCRIPT_UPDATE
    call_id: str
    message: LiveTranscriptMessage


class LiveWhisperSentEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.WHISPER_SENT
    call_id: str
    text: str


class LiveWhisperRequest(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class LiveDocumentReadyEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.DOCUMENT_READY
    document_id: str
    filename: str


class LiveDocumentFailedEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.DOCUMENT_FAILED
    document_id: str
    filename: str
    error: str


class LiveWebsiteCrawlStartedEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.WEBSITE_CRAWL_STARTED
    website_source_id: str


class LiveWebsiteCrawlProgressEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.WEBSITE_CRAWL_PROGRESS
    website_source_id: str
    pages_crawled: int
    max_pages: int


class LiveWebsiteCrawlCompleteEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.WEBSITE_CRAWL_COMPLETE
    website_source_id: str
    page_count: int


class LiveWebsiteCrawlFailedEvent(BaseLiveEvent):
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.WEBSITE_CRAWL_FAILED
    website_source_id: str
    error: str


class LivePhoneStatusChangedEvent(BaseLiveEvent):
    # Pushed when a billable rented / BYOC FWD phone transitions between
    # ACTIVE / SUSPENDED / RELEASED so an open Settings tab updates without
    # a manual refresh. Mirrors the call-event pattern used elsewhere.
    type: LiveMessageTypeEnum = LiveMessageTypeEnum.PHONE_STATUS_CHANGED
    phone_id: str
    status: str
