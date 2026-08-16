from enum import StrEnum


class EnvironmentEnum(StrEnum):
    DEV = "dev"
    PROD = "prod"
    TEST = "test"


class LanguageEnum(StrEnum):
    EN = "en"
    RU = "ru"


class CurrencyEnum(StrEnum):  # ISO 4217 codes
    EUR = "EUR"
    USD = "USD"
    RUB = "RUB"
    BYN = "BYN"
    KZT = "KZT"


class CountryCodeEnum(StrEnum):
    RU = "RU"
    BY = "BY"
    KZ = "KZ"


class WorkspaceRoleEnum(StrEnum):
    OWNER = "owner"  # full control, can delete workspace, manage billing
    ADMIN = "admin"  # can manage members, invites, all resources
    MEMBER = "member"  # can create/edit resources, make calls
    VIEWER = "viewer"  # read-only access

    @property
    def rank(self) -> int:
        return WORKSPACE_ROLE_RANK[self]

    def can_assign(self, target: "WorkspaceRoleEnum") -> bool:
        # You may grant roles up to your own level — but never OWNER (ownership moves only via transfer).
        return target is not WorkspaceRoleEnum.OWNER and target.rank <= self.rank


WORKSPACE_ROLE_RANK = {
    WorkspaceRoleEnum.VIEWER: 0,
    WorkspaceRoleEnum.MEMBER: 1,
    WorkspaceRoleEnum.ADMIN: 2,
    WorkspaceRoleEnum.OWNER: 3,
}


class TokenTypeEnum(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"
    RESET = "reset"
    VERIFY = "verify"
    DEMO = "demo"
    STREAM = "stream"


class TaskSkipReasonEnum(StrEnum):
    # Stable reason codes for taskiq skipped/error returns — tests and monitoring assert on these values.
    OUTSIDE_CALLING_HOURS = "outside_calling_hours"
    CALL_NOT_FOUND = "call_not_found"
    NO_MEMBERS = "no_members"
    NO_CHANNELS = "no_channels"
    ALREADY_PROCESSED = "already_processed"


class HealthStatusEnum(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    SHUTTING_DOWN = "shutting_down"
