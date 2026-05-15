from pathlib import Path

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.enums.billing import PaymentProviderEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum, EnvironmentEnum

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")

    OPENAI_API_KEY: str = Field(default="")
    GOOGLE_API_KEY: str = Field(default="")
    YANDEX_API_KEY: str = Field(default="")
    YANDEX_FOLDER_ID: str = Field(default="")
    OPENROUTER_API_KEY: str = Field(default="")
    TIMEWEB_AI_API_KEY: str = Field(default="")

    TWILIO_ACCOUNT_SID: str = Field(default="")
    TWILIO_AUTH_SID: str = Field(default="")
    TWILIO_AUTH_TOKEN: str = Field(default="")
    TWILIO_TEST_CALL_PHONE_NUMBER: str = Field(default="")

    VOXIMPLANT_ACCOUNT_ID: str = Field(default="")
    VOXIMPLANT_API_KEY_ID: str = Field(default="")
    VOXIMPLANT_RULE_ID: str = Field(default="")
    VOXIMPLANT_REGULATION_ADDRESS_ID: str = Field(default="")
    VOXIMPLANT_WEBHOOK_SECRET: str = Field(default="")

    ALLOWED_ORIGINS: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    DOMAIN: str = Field(default="")
    PORT: int = Field(default=8000)
    PUBLIC_BASE_URL: str = Field(default="http://localhost:3000")

    REGION: CountryCodeEnum = Field(default=CountryCodeEnum.RU)
    DEFAULT_CURRENCY: CurrencyEnum = Field(default=CurrencyEnum.RUB)
    LEGAL_ENTITY_NAME: str = Field(default="ООО «Аллоя»")
    LEGAL_ENTITY_NAME_LATIN: str = Field(default="OOO Alloya")
    LEGAL_ENTITY_ADDRESS: str = Field(default="Санкт-Петербург")
    EMAIL_DOMAIN: str = Field(default="alloya.ru")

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

    TBANK_BUSINESS_API_TOKEN: str = Field(default="")
    TBANK_BUSINESS_BASE_URL: str = Field(default="https://business.tbank.ru/openapi/api")
    TBANK_BUSINESS_ACCOUNT_NUMBER: str = Field(default="")
    TBANK_BUSINESS_WEBHOOK_USER: str = Field(default="")
    TBANK_BUSINESS_WEBHOOK_PASSWORD: str = Field(default="")

    TOCHKA_BUSINESS_API_TOKEN: str = Field(default="")
    TOCHKA_BUSINESS_BASE_URL: str = Field(default="https://enter.tochka.com/uapi")
    TOCHKA_BUSINESS_ACCOUNT_NUMBER: str = Field(default="")
    TOCHKA_BUSINESS_BIC: str = Field(default="")
    TOCHKA_BUSINESS_CUSTOMER_CODE: str = Field(default="")
    TOCHKA_BUSINESS_MERCHANT_ID: str = Field(default="")
    TOCHKA_BUSINESS_WEBHOOK_PUBLIC_KEY_URL: str = Field(
        default="https://enter.tochka.com/doc/openapi/static/keys/public"
    )

    PRIMARY_WIRE_PROVIDER: PaymentProviderEnum = Field(default=PaymentProviderEnum.TBANK_BUSINESS)

    DADATA_API_KEY: str = Field(default="")

    SECRET_KEY: str = Field(default="dev-secret-key-change-in-production")
    INTERNAL_API_KEY: str = Field(default="dev-internal-api-key-change-in-production")

    INTEGRATION_ENCRYPTION_KEY_V1: str = Field(default="")
    INTEGRATION_ENCRYPTION_KEY_V2: str = Field(default="")
    INTEGRATION_ENCRYPTION_CURRENT_VERSION: int = Field(default=1)

    YCLIENTS_PARTNER_TOKEN: str = Field(default="")
    YCLIENTS_APPLICATION_ID: int | None = Field(default=None)
    YCLIENTS_API_KEY: str = Field(default="")
    YCLIENTS_USER_TOKEN: str = Field(default="")
    ENVIRONMENT: EnvironmentEnum = Field(default=EnvironmentEnum.DEV)
    DEBUG: bool = Field(default=False)

    @computed_field
    @property
    def EMAIL_HELLO(self) -> str:
        return f"hello@{self.EMAIL_DOMAIN}"

    @computed_field
    @property
    def EMAIL_SUPPORT(self) -> str:
        return f"support@{self.EMAIL_DOMAIN}"

    @computed_field
    @property
    def EMAIL_OPS(self) -> str:
        return f"ops@{self.EMAIL_DOMAIN}"

    @computed_field
    @property
    def EMAIL_DEMO(self) -> str:
        return f"demo@{self.EMAIL_DOMAIN}"

    @computed_field
    @property
    def EMAIL_BILLING(self) -> str:
        return f"billing@{self.EMAIL_DOMAIN}"

    @computed_field
    @property
    def EMAIL_PRIVACY(self) -> str:
        return f"privacy@{self.EMAIL_DOMAIN}"

    @computed_field
    @property
    def PRIVACY_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/privacy"

    @computed_field
    @property
    def TERMS_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/terms"


CONFIG = Config()
