from enum import StrEnum


class ComplianceAuditActionEnum(StrEnum):
    EXPORT = "export"
    ERASE = "erase"


class ExternalObjectKindEnum(StrEnum):
    STORAGE_OBJECT = "storage_object"
    VECTOR_STORE = "vector_store"
    YANDEX_FILE = "yandex_file"
