from enum import IntEnum


class WebSocketCloseEnum(IntEnum):
    AUTH_FAILED = 4001
    BILLING_BLOCKED = 4003
    NOT_FOUND = 4004
    NO_ASSISTANT_CONFIG = 4005
    CALL_NOT_ACTIVE = 4010
    INTERNAL_ERROR = 4500
    STREAM_UNAVAILABLE = 4503

    @property
    def reason(self) -> str:
        return WEBSOCKET_CLOSE_REASONS[self]


WEBSOCKET_CLOSE_REASONS = {
    WebSocketCloseEnum.AUTH_FAILED: "Authentication failed",
    WebSocketCloseEnum.BILLING_BLOCKED: "Workspace is not allowed to place calls",
    WebSocketCloseEnum.NOT_FOUND: "Not found",
    WebSocketCloseEnum.NO_ASSISTANT_CONFIG: "Call has no assistant configuration",
    WebSocketCloseEnum.CALL_NOT_ACTIVE: "Call is not active",
    WebSocketCloseEnum.INTERNAL_ERROR: "Internal error",
    WebSocketCloseEnum.STREAM_UNAVAILABLE: "Live stream unavailable",
}
