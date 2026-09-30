from pathlib import Path

from pydantic import Field, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from src.ai.eou.constants import EOU_PROBABILITY_CEILING
from src.enums.assistant import VoiceEngineEnum
from src.enums.billing import PaymentProviderEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum, EnvironmentEnum
from src.enums.knowledge import KnowledgeBackendEnum

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ROOT / ".env"), extra="ignore")

    OPENAI_API_KEY: str = Field(default="")
    YANDEX_API_KEY: str = Field(default="")
    YANDEX_FOLDER_ID: str = Field(default="")
    YANDEX_REALTIME_BASE_URL: str = Field(default="wss://ai.api.cloud.yandex.net")
    YANDEX_BASE_URL: str = Field(default="https://ai.api.cloud.yandex.net/v1")
    SPEECHKIT_TTS_ENDPOINT: str = Field(default="tts.api.cloud.yandex.net:443")
    YCLIENTS_BASE_URL: str = Field(default="https://api.yclients.com")
    SPEECHKIT_STT_ENDPOINT: str = Field(default="stt.api.cloud.yandex.net:443")
    SPEECHKIT_TLS: bool = Field(default=True)
    TIMEWEB_AI_API_KEY: str = Field(default="")
    OPENROUTER_API_KEY: str = Field(default="")
    GOOGLE_API_KEY: str = Field(default="")

    LIVEKIT_WEBHOOK_SECRET: str = Field(default="")
    LIVEKIT_API_URL: str = Field(default="")
    LIVEKIT_API_KEY: str = Field(default="")
    LIVEKIT_API_SECRET: str = Field(default="")
    LIVEKIT_SIP_STATIC_IP: str = Field(default="")
    LIVEKIT_SIP_OUTBOUND_TRUNK_NAME: str = Field(default="exolve-outbound")
    LIVEKIT_BACKEND_BASE_URL: str = Field(default="http://localhost:8000")

    EXOLVE_API_TOKEN: str = Field(default="")
    EXOLVE_ALLOW_NUMBER_PURCHASE: bool = Field(default=False)
    CALL_SIGNATURE_ENABLED: bool = Field(default=False)

    PLATFORM_CALLER_ID: str = Field(default="")

    ALLOWED_ORIGINS: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    DOMAIN: str = Field(default="")
    PUBLIC_BASE_URL: str = Field(default="http://localhost:3000")

    TIMEZONE: str = Field(default="Europe/Moscow")
    REGION: CountryCodeEnum = Field(default=CountryCodeEnum.RU)
    DEFAULT_CURRENCY: CurrencyEnum = Field(default=CurrencyEnum.RUB)
    PUBLIC_LEGAL_ENTITY_NAME: str = Field(default="аллоя")
    PUBLIC_LEGAL_ENTITY_NAME_LATIN: str = Field(default="Alloya")
    EMAIL_DOMAIN: str = Field(default="alloya.ru")

    DATABASE_URL: str = Field(default="postgresql+asyncpg://postgres:postgres@db:5432/alloya")
    DATABASE_SSL: str = Field(default="")

    REDIS_URL: str = Field(default="redis://redis:6379/0")

    STORAGE_ENDPOINT: str = Field(default="http://storage:9000")
    STORAGE_ACCESS_KEY: str = Field(default="alloya-local")
    STORAGE_SECRET_KEY: str = Field(default="alloya-local-secret")
    STORAGE_BUCKET: str = Field(default="alloya")
    STORAGE_PUBLIC_ENDPOINT: str = Field(default="")
    RETENTION_CALL_DAYS: int = Field(default=365)
    KNOWLEDGE_BACKEND: KnowledgeBackendEnum = Field(default=KnowledgeBackendEnum.VECTOR_STORE)
    FAKE_KNOWLEDGE_DIR: str = Field(default="")

    POSTBOX_ACCESS_KEY: str = Field(default="")
    POSTBOX_SECRET_KEY: str = Field(default="")
    POSTBOX_ENDPOINT: str = Field(default="https://postbox.cloud.yandex.net")
    POSTBOX_REGION: str = Field(default="ru-central1")
    EMAIL_ENABLED: bool = Field(default=True)

    METRICA_ENABLED: bool = Field(default=False)
    METRICA_OAUTH_TOKEN: str = Field(default="")
    METRICA_COUNTER_ID: str = Field(default="")

    TELEGRAM_BOT_TOKEN: str = Field(default="")
    TELEGRAM_BOT_USERNAME: str = Field(default="")
    TELEGRAM_WEBHOOK_SECRET: str = Field(default="")
    TELEGRAM_PROXY_URL: str = Field(default="")
    MAX_BOT_TOKEN: str = Field(default="")
    MAX_BOT_USERNAME: str = Field(default="")
    MAX_WEBHOOK_SECRET: str = Field(default="")
    VAPID_PRIVATE_KEY: str = Field(default="")
    VAPID_PUBLIC_KEY: str = Field(default="")
    VAPID_SUBJECT: str = Field(default="")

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

    PRIMARY_WIRE_PROVIDER: PaymentProviderEnum = Field(default=PaymentProviderEnum.TOCHKA_BUSINESS)
    PRIMARY_CARD_PROVIDER: PaymentProviderEnum = Field(default=PaymentProviderEnum.CLOUDPAYMENTS)

    REALTIME_MODEL: str = Field(default="speech-realtime-max-tts-live")
    VOICE_ENGINE: VoiceEngineEnum = Field(default=VoiceEngineEnum.CASCADE)
    VOICE_ANSWER_MODEL: str = Field(default="deepseek-v4.1-flash")
    EOU_MODEL_PATH: str = Field(default="/usr/local/share/alloya/smart-turn-v3.2.onnx")
    SPEECH_GATE_MODEL_PATH: str = Field(default="/usr/local/share/alloya/silero-vad.onnx")
    EOU_RUNG_THRESHOLDS: tuple[float, ...] = Field(default=(0.97, 0.96, 0.77))
    MANUAL_REPLY_DELAY_MS: int = Field(default=150)
    SILENCE_TIMEOUT_SECONDS: int = Field(default=30, ge=18)

    SENTRY_DSN: str = Field(default="")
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
    APP_VERSION: str = Field(default="0.0.0-dev")

    @field_validator("DATABASE_URL")
    @classmethod
    def _force_async_driver(cls, v: str) -> str:
        for prefix in ("postgresql://", "postgres://"):
            if v.startswith(prefix):
                return "postgresql+asyncpg://" + v[len(prefix) :]
        return v

    @field_validator("EOU_RUNG_THRESHOLDS")
    @classmethod
    def eou_rungs_are_probabilities(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        if not 1 <= len(value) <= 3 or not all(0.0 < t <= EOU_PROBABILITY_CEILING for t in value):
            raise ValueError(
                "EOU_RUNG_THRESHOLDS needs one to three thresholds, each above 0 and at most "
                f"{EOU_PROBABILITY_CEILING}: the detector never scores higher, so a larger value is a rung that can never fire"
            )
        return value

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

    @property
    def BRAND_MARK_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/apple-touch-icon.png"

    @computed_field
    @property
    def PRIVACY_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/privacy"

    @computed_field
    @property
    def TERMS_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/terms"

    @property
    def BILLING_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/dashboard/settings?tab=billing"

    @property
    def PARTNER_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/dashboard/settings?tab=partner"

    @property
    def NUMBERS_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/dashboard/numbers"

    @property
    def CALLS_URL(self) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/dashboard/calls"

    def call_url(self, call_id) -> str:
        return f"{self.CALLS_URL}/{call_id}"

    def invite_url(self, invite_code: str) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/join?invite={invite_code}"

    def password_reset_url(self, reset_token: str) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/password/reset?token={reset_token}"

    def verify_email_url(self, verify_token: str) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/verify-email?token={verify_token}"


CONFIG = Config()
