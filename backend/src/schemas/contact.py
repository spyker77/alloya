from typing import Literal

from pydantic import BaseModel, EmailStr, Field

from src.security.bot_traps import BotTrapFields


class ContactMessageCreate(BotTrapFields):
    name: str = Field(..., min_length=1, max_length=200)
    email: EmailStr
    message: str = Field(..., min_length=1, max_length=5000)


class ContactMessageResponse(BaseModel):
    status: Literal["ok"] = "ok"
