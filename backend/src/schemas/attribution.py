from datetime import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, HttpUrl, ValidationError, field_validator


class WorkspaceAttribution(BaseModel):
    yclid: str | None = Field(None, max_length=64)
    gclid: str | None = Field(None, max_length=128)
    ym_client_id: str | None = Field(None, max_length=32)
    utm_source: str | None = Field(None, max_length=255)
    utm_medium: str | None = Field(None, max_length=255)
    utm_campaign: str | None = Field(None, max_length=255)
    utm_content: str | None = Field(None, max_length=255)
    utm_term: str | None = Field(None, max_length=255)
    referrer: str | None = Field(None, max_length=253, description="Хост источника перехода, без пути и параметров")
    landing_page: str | None = Field(None, max_length=1024, description="Путь страницы входа, без параметров")
    captured_at: datetime | None = None
    last_yclid: str | None = Field(None, max_length=64)
    last_gclid: str | None = Field(None, max_length=128)
    last_utm_source: str | None = Field(None, max_length=255)
    last_utm_medium: str | None = Field(None, max_length=255)
    last_utm_campaign: str | None = Field(None, max_length=255)
    last_utm_content: str | None = Field(None, max_length=255)
    last_utm_term: str | None = Field(None, max_length=255)
    last_referrer: str | None = Field(None, max_length=253, description="Хост последнего непрямого перехода")
    last_landing_page: str | None = Field(
        None,
        max_length=1024,
        description="Путь страницы последнего непрямого входа, без параметров",
    )
    last_captured_at: datetime | None = None
    last_paid_yclid: str | None = Field(
        None,
        max_length=64,
        description="Последний рекламный клик Яндекса, независимо от последнего перехода",
    )
    last_paid_gclid: str | None = Field(
        None,
        max_length=128,
        description="Последний рекламный клик Google, независимо от последнего перехода",
    )

    @field_validator("referrer", "last_referrer", mode="before")
    @classmethod
    def referrer_host(cls, value: str | None) -> str | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            return HttpUrl(value if "://" in value else f"https://{value}").host
        except ValidationError:
            return None

    @field_validator("landing_page", "last_landing_page", mode="before")
    @classmethod
    def landing_path(cls, value: str | None) -> str | None:
        if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
            return None
        return urlsplit(value).path[:1024]
