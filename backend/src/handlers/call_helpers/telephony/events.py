from dataclasses import dataclass


@dataclass
class TelephonyStreamStarted:
    stream_id: str


@dataclass
class TelephonyMediaReceived:
    audio_payload: str  # base64-encoded audio in provider-native format
    timestamp: int


@dataclass
class TelephonyStreamStopped:
    pass


@dataclass
class TelephonyMarkReceived:
    name: str


@dataclass
class TelephonyDTMFReceived:
    digit: str


type TelephonyEvent = (
    TelephonyStreamStarted
    | TelephonyMediaReceived
    | TelephonyStreamStopped
    | TelephonyMarkReceived
    | TelephonyDTMFReceived
)
