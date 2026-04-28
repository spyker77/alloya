from typing import Literal

from pydantic import BaseModel, EmailStr, Field


class ContactMessageCreate(BaseModel):
    # `website` is a honeypot (must stay empty); submissions within ~2s of rendered_at_ms
    # are also treated as bots. Both silently accepted (200 OK) but never enqueued.
    name: str = Field(..., min_length=1, max_length=200)
    email: EmailStr
    message: str = Field(..., min_length=1, max_length=5000)

    # Bot traps — not user-facing.
    website: str | None = Field(default=None, max_length=500)
    rendered_at_ms: int | None = Field(default=None, ge=0)


class ContactMessageResponse(BaseModel):
    status: Literal["ok"] = "ok"
