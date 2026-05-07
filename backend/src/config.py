from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.enums.common import EnvironmentEnum


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env"), extra="ignore")

    OPENAI_API_KEY: str = Field(default="")
    GOOGLE_API_KEY: str = Field(default="")
    YANDEX_API_KEY: str = Field(default="")
    YANDEX_FOLDER_ID: str = Field(default="")
    OPENROUTER_API_KEY: str = Field(default="")

    TWILIO_ACCOUNT_SID: str = Field(default="")
    TWILIO_AUTH_SID: str = Field(default="")
    TWILIO_AUTH_TOKEN: str = Field(default="")
    TWILIO_TEST_CALL_PHONE_NUMBER: str = Field(default="")

    VOXIMPLANT_ACCOUNT_ID: str = Field(default="")
    VOXIMPLANT_API_KEY_ID: str = Field(default="")
    VOXIMPLANT_RULE_ID: str = Field(default="")
    VOXIMPLANT_REGULATION_ADDRESS_ID: str = Field(default="")
    # Shared HMAC secret between the VoxEngine inbound scenario JS and our
    # backend webhook adapter. Empty in dev / tests (signature check is
    # skipped with a warning); MUST be set in prod to prevent webhook spoofing.
    VOXIMPLANT_WEBHOOK_SECRET: str = Field(default="")

    ALLOWED_ORIGINS: list[str] = Field(default=["http://localhost:3000", "https://alloya.ru"])
    DOMAIN: str = Field(default="")
    PORT: int = Field(default=8000)
    PUBLIC_BASE_URL: str = Field(default="https://alloya.ru")

    DATABASE_URL: str = Field(default="postgresql+asyncpg://postgres:postgres@db:5432/alloya")

    REDIS_URL: str = Field(default="redis://redis:6379/0")

    STORAGE_ENDPOINT: str = Field(default="http://minio:9000")
    STORAGE_ACCESS_KEY: str = Field(default="minioadmin")
    STORAGE_SECRET_KEY: str = Field(default="minioadmin")
    STORAGE_BUCKET: str = Field(default="alloya")
    STORAGE_RECORDING_EXPIRATION_DAYS: int = Field(default=365)

    QDRANT_HOST: str = Field(default="qdrant")
    QDRANT_PORT: int = Field(default=6333)

    UNIONE_API_KEY: str = Field(default="")
    FIRECRAWL_API_KEY: str = Field(default="")
    MISTRAL_API_KEY: str = Field(default="")
    LLAMAPARSE_API_KEY: str = Field(default="")
    EMAIL_ENABLED: bool = Field(default=True)

    # *_WEBHOOK_SECRET MUST differ from the bot token — token grants full Bot API access
    # and would leak into proxy/CDN logs if reused as a webhook secret.
    TELEGRAM_BOT_TOKEN: str = Field(default="")
    TELEGRAM_BOT_USERNAME: str = Field(default="")
    TELEGRAM_WEBHOOK_SECRET: str = Field(default="")
    MAX_BOT_TOKEN: str = Field(default="")
    MAX_BOT_USERNAME: str = Field(default="")
    MAX_WEBHOOK_SECRET: str = Field(default="")

    CLOUDPAYMENTS_PUBLIC_ID: str = Field(default="")
    CLOUDPAYMENTS_API_SECRET: str = Field(default="")
    BEPAID_SHOP_ID: str = Field(default="")
    BEPAID_SECRET_KEY: str = Field(default="")

    # Ops inbox for manual workflows (wire-invoice requests, etc.).
    OPS_NOTIFICATION_EMAIL: str = Field(default="")

    SECRET_KEY: str = Field(default="dev-secret-key-change-in-production")
    INTERNAL_API_KEY: str = Field(default="dev-internal-api-key-change-in-production")

    # Fernet keys for Integration Hub credentials. V2 is a rotation slot
    # (set it + bump CURRENT_VERSION to 2 to begin rotation).
    # Storage convention: urlsafe-base64 32-byte key WITHOUT ``=`` padding (43 chars).
    INTEGRATION_ENCRYPTION_KEY_V1: str = Field(default="")
    INTEGRATION_ENCRYPTION_KEY_V2: str = Field(default="")
    INTEGRATION_ENCRYPTION_CURRENT_VERSION: int = Field(default=1)

    # YCLIENTS marketplace integration credentials (issued post partner approval).
    YCLIENTS_PARTNER_TOKEN: str = Field(default="")
    YCLIENTS_APPLICATION_ID: int | None = Field(default=None)
    YCLIENTS_API_KEY: str = Field(default="")
    # Bearer token of the system user attached to our YCLIENTS application — same for
    # every salon install; combined with each salon's company_id for scoped requests.
    YCLIENTS_USER_TOKEN: str = Field(default="")
    ENVIRONMENT: EnvironmentEnum = Field(default=EnvironmentEnum.DEV)
    DEBUG: bool = Field(default=False)


CONFIG = Config()
