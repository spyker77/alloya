from enum import StrEnum


class IntegrationProviderEnum(StrEnum):
    YCLIENTS = "yclients"
    BITRIX24 = "bitrix24"
    AMOCRM = "amocrm"
    RETAILCRM = "retailcrm"
    IIKO = "iiko"
    BNOVO = "bnovo"


class IntegrationAuthTypeEnum(StrEnum):
    STATIC_TOKEN = "static_token"
    WEBHOOK_URL = "webhook_url"
    LONG_LIVED_TOKEN = "long_lived_token"
    OAUTH2 = "oauth2"
    MARKETPLACE_INSTALL = "marketplace_install"


class IntegrationStatusEnum(StrEnum):
    ACTIVE = "active"
    NEEDS_REAUTH = "needs_reauth"
    DISABLED = "disabled"
    ERROR = "error"


class IntegrationOutcomeStatusEnum(StrEnum):
    READ = "read"
    CONFIRMED = "confirmed"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    UNKNOWN = "unknown"
    BLOCKED = "blocked"
    READBACK_REQUIRED = "readback_required"


class IntegrationAuthFieldKindEnum(StrEnum):
    TEXT = "text"
    SECRET = "secret"
    URL = "url"
