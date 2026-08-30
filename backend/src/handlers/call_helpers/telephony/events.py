from dataclasses import dataclass

from src.handlers.call_helpers.caller_vad import VadEvent


@dataclass(frozen=True)
class TelephonyStreamStarted:
    stream_id: str
    voice_events: bool = False


@dataclass(frozen=True)
class TelephonyMediaReceived:
    audio_payload: str  # base64-encoded audio in provider-native format
    timestamp: int
    track: str = "caller"


@dataclass(frozen=True)
class TelephonyStreamStopped:
    pass


@dataclass(frozen=True)
class TelephonyMarkReceived:
    name: str


@dataclass(frozen=True)
class TelephonyDTMFReceived:
    digit: str


@dataclass(frozen=True)
class TelephonyCallerVadEvent:
    event: VadEvent


type TelephonyEvent = (
    TelephonyStreamStarted
    | TelephonyMediaReceived
    | TelephonyStreamStopped
    | TelephonyMarkReceived
    | TelephonyDTMFReceived
    | TelephonyCallerVadEvent
)
