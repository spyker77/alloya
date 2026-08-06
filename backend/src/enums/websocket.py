from enum import IntEnum


class WebSocketCloseEnum(IntEnum):
    AUTH_FAILED = 4001  # token missing, invalid, or no longer resolves to a user
    BILLING_BLOCKED = 4003  # workspace has no active subscription / balance
    NOT_FOUND = 4004  # call or assistant does not exist in this workspace
    NO_ASSISTANT_CONFIG = 4005  # call exists but carries no assistant configuration
    CALL_NOT_ACTIVE = 4010  # call exists but is no longer in progress
    INTERNAL_ERROR = 4500  # our fault, not the client's — retrying the same token may work
    STREAM_UNAVAILABLE = 4503  # Valkey pub/sub could not be subscribed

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
