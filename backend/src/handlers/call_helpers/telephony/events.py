from dataclasses import dataclass


@dataclass(frozen=True)
class TelephonyStreamStarted:
    stream_id: str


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


type TelephonyEvent = (
    TelephonyStreamStarted
    | TelephonyMediaReceived
    | TelephonyStreamStopped
    | TelephonyMarkReceived
    | TelephonyDTMFReceived
)
