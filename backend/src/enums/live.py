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
    WEBSITE_CRAWL_STARTED = "website_crawl_started"
    WEBSITE_CRAWL_PROGRESS = "website_crawl_progress"
    WEBSITE_CRAWL_COMPLETE = "website_crawl_complete"
    WEBSITE_CRAWL_FAILED = "website_crawl_failed"
    PHONE_STATUS_CHANGED = "phone_status_changed"
