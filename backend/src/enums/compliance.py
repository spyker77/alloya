from enum import StrEnum


class ComplianceAuditActionEnum(StrEnum):
    EXPORT = "export"
    ERASE = "erase"


class ExternalObjectKindEnum(StrEnum):
    STORAGE_OBJECT = "storage_object"
    VECTOR_STORE = "vector_store"
    YANDEX_FILE = "yandex_file"
    SIP_TRUNK = "sip_trunk"
    SIP_DISPATCH_RULE = "sip_dispatch_rule"
    SIP_OUTBOUND_ROUTE = "sip_outbound_route"
