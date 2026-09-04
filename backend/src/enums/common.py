from enum import StrEnum


class EnvironmentEnum(StrEnum):
    DEV = "dev"
    PROD = "prod"
    TEST = "test"


class LanguageEnum(StrEnum):
    EN = "en"
    RU = "ru"


class CurrencyEnum(StrEnum):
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
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"

    @property
    def rank(self) -> int:
        return WORKSPACE_ROLE_RANK[self]

    def can_assign(self, target: "WorkspaceRoleEnum") -> bool:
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
