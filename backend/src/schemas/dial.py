from uuid import UUID

from pydantic import BaseModel, Field

from src.enums.telephony import CallStatusEnum
from src.security.bot_traps import BotTrapFields
from src.security.phone import E164_PATTERN

CALL_CONTEXT_MAX_CHARS = 1000


class DialRequest(BaseModel):
    called_number: str = Field(..., min_length=8, max_length=16, pattern=E164_PATTERN)
    assistant_id: UUID
    phone_number_id: UUID | None = None
    client_reference: str | None = Field(default=None, max_length=255)
    context: str | None = Field(default=None, max_length=CALL_CONTEXT_MAX_CHARS)


class DialResponse(BaseModel):
    call_id: UUID
    status: CallStatusEnum
    message: str


class DemoCallRequest(BotTrapFields):
    phone_number: str = Field(..., min_length=8, max_length=16, pattern=E164_PATTERN)
    context: str | None = Field(default=None, max_length=50)
    locale: str | None = Field(default=None, max_length=5)


class DemoCallResponse(BaseModel):
    status: str
    message: str
    call_id: str
    ws_token: str
