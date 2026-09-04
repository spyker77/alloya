from pydantic import BaseModel, Field

from src.security.phone import E164_PATTERN


class ErasureRequest(BaseModel):
    phone_number: str = Field(
        ...,
        min_length=8,
        max_length=16,
        pattern=E164_PATTERN,
        description="Phone number to erase data for",
    )


class ErasureResponse(BaseModel):
    phone_number: str
    calls_deleted: int
    recordings_deleted: int
    recordings_deferred: int
    campaigns_scrubbed: int


class ExportCallResponse(BaseModel):
    call_id: str
    direction: str
    called_number: str
    outgoing_number: str
    status: str
    started_at: str | None
    ended_at: str | None
    duration: int
    summary: str | None
    sentiment: str | None
    outcome: str | None
    messages: list[dict]


class ExportResponse(BaseModel):
    phone_number: str
    total_calls: int
    calls: list[ExportCallResponse]
