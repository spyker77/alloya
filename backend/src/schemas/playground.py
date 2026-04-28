# WebSocket protocol schemas — documentation only; the socket uses raw JSON, not Pydantic serialization.

from typing import Literal

from pydantic import BaseModel

from src.enums.telephony import MessageRoleEnum, SpeakerEnum


class PlaygroundMessage(BaseModel):
    speaker: SpeakerEnum
    content: str
    timestamp: float  # Unix ms


class WebCallAudioChunk(BaseModel):
    audio: str  # base64 PCM16 24kHz


class ChatMessage(BaseModel):
    role: MessageRoleEnum | Literal["tool"]
    content: str | None = None
    tool_calls: list[dict] | None = None
    tool_call_id: str | None = None
