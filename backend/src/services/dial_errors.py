from uuid import UUID

from src.services.do_not_call import DO_NOT_CALL_DETAIL


class DialError(Exception):
    pass


class DestinationBlocked(DialError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class AssistantNotFound(DialError):
    pass


class DoNotCall(DialError):
    def __init__(self) -> None:
        super().__init__(DO_NOT_CALL_DETAIL)


class BillingNotAllowed(DialError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class NoPhoneNumber(DialError):
    pass


class ScheduledInPast(DialError):
    pass


class ClientReferenceConflict(DialError):
    def __init__(self, existing_call_id: UUID):
        self.existing_call_id = existing_call_id
