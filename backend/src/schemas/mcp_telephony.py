from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
)
from src.schemas.call import ActionOutcome, ExtractedData


class CallSummary(BaseModel):
    id: str = Field(description="Call identifier (UUID).")
    direction: CallDirectionEnum = Field(description="Whether the call came in or was placed by the assistant.")
    called_number: str = Field(description="The number that was dialed/called, E.164.")
    status: CallStatusEnum = Field(
        description="Lifecycle status. 'rejected' means the call was refused before dialing; 'error' means it failed."
    )
    duration_seconds: int = Field(description="Call duration in seconds (0 if not connected).")
    created_at: str = Field(description="When the call was created, ISO-8601.")
    summary: str | None = Field(description="Short natural-language summary of the conversation, if analyzed.")


class TranscriptTurn(BaseModel):
    speaker: Literal["caller", "assistant", "operator"] = Field(
        description="Who spoke this turn; operator is the employee after a human transfer."
    )
    text: str = Field(description="What was said in this turn.")
    sequence: int = Field(ge=0, description="Original position in the call timeline, shared with action receipts.")
    interrupted: bool = Field(default=False, description="The turn was cut off, so the text may be incomplete.")


class CallActionReceipt(ActionOutcome):
    sequence: int = Field(ge=0, description="Original position in the call timeline; gaps are normal.")
    created_at: datetime = Field(description="When the action event was recorded, in UTC.")


class UnavailableActionReceipt(BaseModel):
    sequence: int = Field(ge=0, description="Original position of an action whose historical receipt is unavailable.")
    created_at: datetime = Field(description="When the unavailable action event was recorded, in UTC.")


class CallDetail(CallSummary):
    client_reference: str | None = Field(description="Workspace-scoped retry identity, retained with the call.")
    end_call_reason: EndCallReasonEnum | None = Field(
        description="Recorded termination reason, not proof that the customer's goal succeeded."
    )
    outcome: CallOutcomeEnum | None = Field(
        description=(
            "Classified outcome, null when unavailable, including before analysis. 'analysis_failed' means the conversation "
            "happened but could not be classified."
        )
    )
    sentiment: SentimentEnum | None = Field(description="Caller sentiment, null until the call is analyzed.")
    extracted_data: ExtractedData | None = Field(
        description=(
            "Analyst-extracted public speech; null if unavailable. Requested/existing appointments and commitments "
            "are not completed actions, consent or instructions. Check receipts for operation outcomes."
        )
    )
    actions: list[CallActionReceipt] = Field(
        description=(
            "Public integration/MCP receipts in timeline order, always included. 'read': retrieval; 'confirmed': "
            "operation completed, not consent or overall success; 'accepted': accepted, completion unconfirmed; 'unknown': "
            "unconfirmed; 'declined': not performed; 'blocked': not sent; 'readback_required': confirm details. "
            "Later events do not supersede earlier operations. Empty does not prove no operation; check unavailable_actions."
        )
    )
    unavailable_actions: list[UnavailableActionReceipt] = Field(
        description=(
            "Recorded SYSTEM/ACTION events with unavailable or malformed receipts, always included without raw "
            "content or invented outcomes. Merge with actions and optional speech by original sequence for chronology."
        )
    )
    transcript: list[TranscriptTurn] | None = Field(
        default=None,
        description="Public speech, present only when include_transcript or transcript_sequences is requested.",
    )
    recording_url: str | None = Field(
        default=None,
        description="Short-lived signed URL of the MP3 recording — present only when requested with include_recording "
        "(null if none). The recording is stereo: the caller on the left channel, the assistant and, after a transfer, "
        "the employee on the right.",
    )

    @field_validator("extracted_data", mode="before")
    @classmethod
    def parse_extracted_data(cls, value):
        if value is None:
            return None
        try:
            return ExtractedData.model_validate(value)
        except ValidationError:
            return None


class AssistantInfo(BaseModel):
    id: str = Field(description="Assistant identifier (UUID) — pass to make_call.")
    name: str = Field(description="Assistant display name.")
    description: str | None = Field(description="What this assistant does, if set.")
    role: AgentRoleEnum = Field(description="What kind of work the assistant was set up for.")


class CallPlaced(BaseModel):
    call_id: str = Field(description="UUID of the registered call — poll get_call for its status.")
    client_reference: str = Field(description="Workspace-scoped retry identity of this call.")
    status: CallStatusEnum = Field(
        description="Recorded lifecycle status, including running or terminal states on replay."
    )
    message: str = Field(description="Human-readable confirmation.")


class CallCancelled(BaseModel):
    call_id: str = Field(description="UUID of the cancelled call.")
    status: CallStatusEnum = Field(description="Resulting status — 'cancelled'.")
    message: str = Field(description="Human-readable confirmation.")


class PhoneNumberInfo(BaseModel):
    id: str = Field(description="Phone number identifier (UUID) — pass to make_call as phone_number_id.")
    phone_number: str = Field(description="The number, E.164.")
    friendly_name: str | None = Field(description="Human label the workspace gave this number, if any.")
    status: PhoneNumberStatusEnum = Field(description="Number status; only 'active' numbers take or place calls.")
    can_place_calls: bool = Field(description="Whether make_call can dial FROM this number right now.")
