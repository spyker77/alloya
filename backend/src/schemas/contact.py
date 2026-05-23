from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator

from src.security.bot_traps import BotTrapFields


class ContactMessageCreate(BotTrapFields):
    name: str = Field(..., min_length=1, max_length=200)
    email: EmailStr
    message: str = Field(..., min_length=1, max_length=5000)
    pd_consent: bool

    @field_validator("pd_consent")
    @classmethod
    def _require_pd_consent(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Требуется согласие на обработку персональных данных")
        return value


class ContactMessageResponse(BaseModel):
    status: Literal["ok"] = "ok"
