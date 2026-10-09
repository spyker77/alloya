from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field

from src.enums.telephony import CallStatusEnum
from src.security.bot_traps import BotTrapFields
from src.security.phone import E164_PATTERN

CALL_CONTEXT_MAX_CHARS = 1000
CLIENT_REFERENCE_MAX_CHARS = 255


def validate_client_reference(value: str) -> str:
    if not value.strip() or len(value) > CLIENT_REFERENCE_MAX_CHARS:
        raise ValueError(f"client_reference must be nonblank and at most {CLIENT_REFERENCE_MAX_CHARS} characters")
    return value


ClientReference = Annotated[
    str,
    Field(min_length=1, max_length=CLIENT_REFERENCE_MAX_CHARS),
    AfterValidator(validate_client_reference),
]


class DialRequestIdentity(BaseModel):
    called_number: str
    assistant_id: UUID | None
    phone_number_id: UUID | None
    scheduled_at: AwareDatetime | None
    context: str | None


class DialRequest(BaseModel):
    called_number: str = Field(..., min_length=8, max_length=16, pattern=E164_PATTERN)
    assistant_id: UUID
    phone_number_id: UUID | None = None
    client_reference: ClientReference | None = Field(
        default=None,
        description="Workspace-scoped retry identity, retained with the call. Reuse only for the same request.",
    )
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
