from enum import StrEnum


class IntegrationProviderEnum(StrEnum):
    # Each provider lives under src/integrations/<provider>/ and self-registers a ProviderSpec.
    YCLIENTS = "yclients"
    BITRIX24 = "bitrix24"
    AMOCRM = "amocrm"
    RETAILCRM = "retailcrm"
    IIKO = "iiko"
    BNOVO = "bnovo"


class IntegrationAuthTypeEnum(StrEnum):
    STATIC_TOKEN = "static_token"  # long-lived bearer token (Bnovo, iiko, RetailCRM)
    WEBHOOK_URL = "webhook_url"  # secret URL granting API access (Bitrix24 inbound webhooks)
    LONG_LIVED_TOKEN = "long_lived_token"  # OAuth access token from provider UI (amoCRM)
    OAUTH2 = "oauth2"  # reserved for future authorization-code flows
    MARKETPLACE_INSTALL = "marketplace_install"  # provider-initiated install (YCLIENTS marketplace)


class IntegrationStatusEnum(StrEnum):
    ACTIVE = "active"
    NEEDS_REAUTH = "needs_reauth"
    DISABLED = "disabled"
    ERROR = "error"


class IntegrationAuthFieldKindEnum(StrEnum):
    # Shapes a render hint to the frontend form builder for AuthMethod.fields.
    TEXT = "text"
    SECRET = "secret"
    URL = "url"
