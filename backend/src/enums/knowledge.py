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
    STORE_UNREADABLE = "store_unreadable"


class KnowledgeSyncStatusEnum(StrEnum):
    QUEUED = "queued"
    SKIPPED = "skipped"
    SUCCESS = "success"
    ERROR = "error"


class KnowledgeBackendEnum(StrEnum):
    VECTOR_STORE = "vector_store"
    FAKE = "fake"  # for tests
