from dataclasses import dataclass

from src.handlers.call_helpers.caller_vad import VadEvent


@dataclass(frozen=True)
class TelephonyStreamStarted:
    stream_id: str
    voice_events: bool = False
    echo_free_input: bool = False
    reference_voice: bool = False


@dataclass(frozen=True)
class TelephonyMediaReceived:
    audio_payload: str
    timestamp: int
    track: str = "caller"


@dataclass(frozen=True)
class TelephonyMarkReceived:
    name: str


@dataclass(frozen=True)
class TelephonyDTMFReceived:
    digit: str


@dataclass(frozen=True)
class TelephonyCallerVadEvent:
    event: VadEvent


@dataclass(frozen=True)
class TelephonyPlayoutEvent:
    active: bool


type TelephonyEvent = (
    TelephonyStreamStarted
    | TelephonyMediaReceived
    | TelephonyMarkReceived
    | TelephonyDTMFReceived
    | TelephonyCallerVadEvent
    | TelephonyPlayoutEvent
)
