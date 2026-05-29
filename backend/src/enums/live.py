from enum import StrEnum


class LiveMessageTypeEnum(StrEnum):
    CALL_STARTED = "call_started"
    CALL_ENDED = "call_ended"
    TRANSCRIPT_UPDATE = "transcript_update"
    CALL_STATUS_UPDATE = "call_status_update"
    WHISPER_SENT = "whisper_sent"
    DOCUMENT_READY = "document_ready"
    DOCUMENT_FAILED = "document_failed"
    CALL_SNAPSHOT = "call_snapshot"
    PHONE_STATUS_CHANGED = "phone_status_changed"
