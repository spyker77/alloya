from enum import StrEnum


class McpAuthTypeEnum(StrEnum):
    BEARER = "bearer"
    CUSTOM_HEADERS = "custom_headers"
    NONE = "none"
    OAUTH2 = "oauth2"


class McpTransportEnum(StrEnum):
    STREAMABLE_HTTP = "streamable_http"
    SSE = "sse"
