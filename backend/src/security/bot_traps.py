import time

from pydantic import BaseModel, Field

_MIN_FILL_TIME_MS = 2_000


class BotTrapFields(BaseModel):
    fax_number: str | None = Field(default=None, max_length=500)
    rendered_at_ms: int | None = Field(default=None, ge=0)


def looks_like_bot(payload: BotTrapFields) -> str | None:
    if payload.fax_number:
        return "honeypot"
    if payload.rendered_at_ms is not None:
        elapsed_ms = int(time.time() * 1000) - payload.rendered_at_ms
        if 0 <= elapsed_ms < _MIN_FILL_TIME_MS:
            return "timing"
    return None
