from datetime import datetime

from pydantic import BaseModel, Field


class WorkspaceAttribution(BaseModel):
    yclid: str | None = Field(None, max_length=64)
    gclid: str | None = Field(None, max_length=128)
    ym_client_id: str | None = Field(None, max_length=32)
    utm_source: str | None = Field(None, max_length=255)
    utm_medium: str | None = Field(None, max_length=255)
    utm_campaign: str | None = Field(None, max_length=255)
    utm_content: str | None = Field(None, max_length=255)
    utm_term: str | None = Field(None, max_length=255)
    referrer: str | None = Field(None, max_length=1024)
    landing_page: str | None = Field(None, max_length=1024)
    captured_at: datetime | None = None
    last_yclid: str | None = Field(None, max_length=64)
    last_gclid: str | None = Field(None, max_length=128)
    last_utm_source: str | None = Field(None, max_length=255)
    last_utm_medium: str | None = Field(None, max_length=255)
    last_utm_campaign: str | None = Field(None, max_length=255)
    last_utm_content: str | None = Field(None, max_length=255)
    last_utm_term: str | None = Field(None, max_length=255)
    last_landing_page: str | None = Field(None, max_length=1024)
    last_captured_at: datetime | None = None
