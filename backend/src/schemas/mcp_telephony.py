from pydantic import BaseModel, Field


class CallSummary(BaseModel):
    id: str = Field(description="Call identifier (UUID).")
    direction: str = Field(description="Call was 'incoming' or 'outgoing'.")
    called_number: str = Field(description="The number that was dialed/called, E.164.")
    status: str = Field(description="Call status: scheduled, queued, processing, completed, cancelled, or error.")
    duration_seconds: int = Field(description="Call duration in seconds (0 if not connected).")
    created_at: str = Field(description="When the call was created, ISO-8601.")
    summary: str | None = Field(description="Short natural-language summary of the conversation, if analyzed.")


class TranscriptTurn(BaseModel):
    speaker: str = Field(description="Speaks 'caller' or 'assistant'.")
    text: str = Field(description="What was said in this turn.")
    interrupted: bool = Field(default=False, description="Реплика прервана; текст может быть неполным")


class CallDetail(CallSummary):
    outcome: str | None = Field(description="Classified call outcome, if available.")
    sentiment: str | None = Field(description="Caller sentiment (positive/neutral/negative), if available.")
    transcript: list[TranscriptTurn] | None = Field(
        default=None, description="Conversation turns — present only when requested with include_transcript."
    )
    recording_url: str | None = Field(
        default=None,
        description="Short-lived signed recording URL — present only when requested with include_recording (null if none).",
    )


class AssistantInfo(BaseModel):
    id: str = Field(description="Assistant identifier (UUID) — pass to make_call.")
    name: str = Field(description="Assistant display name.")
    description: str | None = Field(description="What this assistant does, if set.")
    role: str = Field(description="Assistant role type, e.g. 'sales_agent', 'support_agent', 'custom'.")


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
    status: str = Field(description="Number status, e.g. 'active' or 'pending'.")
    can_place_calls: bool = Field(description="Whether make_call can dial FROM this number right now.")
