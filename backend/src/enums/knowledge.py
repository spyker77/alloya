from enum import StrEnum


class KnowledgeDocumentStatusEnum(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class KnowledgeSyncReasonEnum(StrEnum):
    MANUAL = "manual"
    FORCE = "force"
    SYNC_MISMATCH = "sync_mismatch"
    NO_READY_DOCS = "no_ready_docs"


class KnowledgeSyncStatusEnum(StrEnum):
    QUEUED = "queued"
    SKIPPED = "skipped"
    SUCCESS = "success"
    ERROR = "error"


class KnowledgeSourceTypeEnum(StrEnum):
    UPLOAD = "upload"
    WEBSITE = "website"


class WebsiteSourceStatusEnum(StrEnum):
    IDLE = "idle"
    CRAWLING = "crawling"
    FAILED = "failed"


class KnowledgeBackendEnum(StrEnum):
    VECTOR_STORE = "vector_store"
    FAKE = "fake"  # for tests
