from enum import StrEnum


class McpAuthTypeEnum(StrEnum):
    BEARER = "bearer"  # static Authorization: Bearer <token> header
    OAUTH2 = "oauth2"  # reserved for the full OAuth 2.1 fast-follow


class McpTransportEnum(StrEnum):
    STREAMABLE_HTTP = "streamable_http"  # current MCP remote transport
    SSE = "sse"  # legacy; some managed servers (e.g. Yandex GitHub app) still use it
