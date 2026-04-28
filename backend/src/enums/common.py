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
    """ISO 3166-1 alpha-2 codes for the markets we operate in.

    Drives: payment provider selection (RU → CloudPayments, BY → bePaid,
    KZ → TBD), tax-ID schema on legal-entity profiles (RU=ИНН, BY=УНП,
    KZ=БИН/ИИН), default currency, default locale, and the compliance-law
    citation rendered on the settings → Соответствие tab.

    A workspace's country is set at creation and rarely changes — moving
    a workspace between jurisdictions has tax-document and number-rental
    implications that aren't a simple field flip.
    """

    RU = "RU"
    BY = "BY"
    KZ = "KZ"


class WorkspaceRoleEnum(StrEnum):
    OWNER = "owner"  # full control, can delete workspace, manage billing
    ADMIN = "admin"  # can manage members, invites, all resources
    MEMBER = "member"  # can create/edit resources, make calls
    VIEWER = "viewer"  # read-only access


class TokenTypeEnum(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"
    DEMO = "demo"


class TaskSkipReasonEnum(StrEnum):
    # Stable reason codes for taskiq skipped/error returns — tests and monitoring assert on these values.
    OUTSIDE_CALLING_HOURS = "outside_calling_hours"
    CALL_NOT_FOUND = "call_not_found"
    NO_MEMBERS = "no_members"
    ALREADY_PROCESSED = "already_processed"
