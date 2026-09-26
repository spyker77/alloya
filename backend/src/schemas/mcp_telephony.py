from typing import Literal

from pydantic import BaseModel, Field

from src.enums.assistant import AgentRoleEnum
from src.enums.telephony import (
    CallDirectionEnum,
    CallOutcomeEnum,
    CallStatusEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
)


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
    speaker: Literal["caller", "assistant"] = Field(description="Who spoke this turn.")
    text: str = Field(description="What was said in this turn.")
    interrupted: bool = Field(default=False, description="The turn was cut off, so the text may be incomplete.")


class CallDetail(CallSummary):
    outcome: CallOutcomeEnum | None = Field(
        description=(
            "Classified outcome, null until the call is analyzed. 'analysis_failed' means the conversation "
            "happened but could not be classified."
        )
    )
    sentiment: SentimentEnum | None = Field(description="Caller sentiment, null until the call is analyzed.")
    transcript: list[TranscriptTurn] | None = Field(
        default=None, description="Conversation turns — present only when requested with include_transcript."
    )
    recording_url: str | None = Field(
        default=None,
        description="Short-lived signed URL of the MP3 recording — present only when requested with include_recording "
        "(null if none). The recording is stereo: the caller on the left channel, the assistant and, after a transfer, "
        "the employee on the right.",
    )


class AssistantInfo(BaseModel):
    id: str = Field(description="Assistant identifier (UUID) — pass to make_call.")
    name: str = Field(description="Assistant display name.")
    description: str | None = Field(description="What this assistant does, if set.")
    role: AgentRoleEnum = Field(description="What kind of work the assistant was set up for.")


class CallPlaced(BaseModel):
    call_id: str = Field(description="UUID of the queued call — poll get_call for its status.")
    status: str = Field(description="Initial status: 'queued' (runs now) or 'scheduled' (runs at the requested time).")
    message: str = Field(description="Human-readable confirmation.")


class CallCancelled(BaseModel):
    call_id: str = Field(description="UUID of the cancelled call.")
    status: str = Field(description="Resulting status — 'cancelled'.")
    message: str = Field(description="Human-readable confirmation.")


class PhoneNumberInfo(BaseModel):
    id: str = Field(description="Phone number identifier (UUID) — pass to make_call as phone_number_id.")
    phone_number: str = Field(description="The number, E.164.")
    friendly_name: str | None = Field(description="Human label the workspace gave this number, if any.")
    status: PhoneNumberStatusEnum = Field(description="Number status; only 'active' numbers take or place calls.")
    can_place_calls: bool = Field(description="Whether make_call can dial FROM this number right now.")
