from dataclasses import dataclass

from src.config import CONFIG


@dataclass(frozen=True)
class CallTimeouts:
    PROVIDER_QUIET_DEADLINE: float = 2.5
    DEAD_AIR_BUDGET: float = 1.2
    KB_SPECULATION_WAIT: float = 1.5
    MIDSTREAM_STALL_DEADLINE: float = 6.0
    SESSION_UPDATED_ACK: float = 1.5

    TELEPHONY_HANGUP_GRACE: float = 5.0
    HANGUP_RETRY_DELAY: float = 2.0
    WEB_HANGUP_GRACE_BUFFER: float = 0.3
    WEB_HANGUP_GRACE: float = 15.0

    SILENCE_CHECK_INTERVAL: float = 0.25
    IDLE_REENGAGE_LEAD: float = 10.0
    IDLE_REENGAGE_MIN_SILENCE: float = 8.0
    HOLD_REASSURE_AT: float = 40.0
    ACTION_GRACE: float = 1.2
    IDLE_ECHO_TAIL: float = 0.6

    INJECTED_CHUNK_SECONDS: float = 0.5
    INJECTED_PLAYBACK_LEAD: float = 0.2
    AUDIO_DRAIN_GRACE: float = 0.2
    AUDIO_PLAYBACK_POLL_INTERVAL: float = 0.05

    RUNNING_COST_BROADCAST_INTERVAL: float = 15.0


@dataclass(frozen=True)
class RealtimeWsConstants:
    OPEN_TIMEOUT: float = 10.0
    PING_INTERVAL: float = 20.0
    PING_TIMEOUT: float = 20.0
    CLOSE_TIMEOUT: float = 5.0
    CONNECT_ATTEMPTS: int = 3
    CONNECT_RETRY_BACKOFF: float = 0.5


@dataclass(frozen=True)
class AudioConstants:
    SAMPLE_RATE: int = 8000
    FRAME_BYTES: int = 320
    SHUTDOWN_TIMEOUT: float = 30.0
    RECORDER_POLL_INTERVAL: float = 0.005
    OFFSET_REWIND_MS: int = 500
    MP3_OUTPUT_SAMPLE_RATE: int = 48000
    MP3_BITRATE: str = "192k"
    WAVEFORM_PEAKS: int = 200


@dataclass(frozen=True)
class NoiseSuppressionConstants:
    LEVEL: int = 2
    AUTO_GAIN_DBFS: int = 0
    RATE: int = 16000
    CHUNK_BYTES: int = 320


@dataclass(frozen=True)
class CallLimits:
    MAX_CALL_LENGTH: int = 900
    MASTER_FAILSAFE_BUFFER: int = 30
    SILENCE_TIMEOUT: int = 30
    HOLD_SILENCE_TIMEOUT: int = 90
    MAX_HANGUP_ATTEMPTS: int = 3
    MAX_TRANSFERS_PER_CALL: int = 3
    MAX_CONSECUTIVE_RECONNECTS: int = 1
    EMPTY_TEXT_RECONNECT_THRESHOLD: int = 2
    RECONNECT_SUMMARY_TURNS: int = 6
    TOOL_SELECTION_TURNS: int = 6
    KB_SYNTH_HISTORY_TURNS: int = 6
    CALLBACK_EXTRACT_TURNS: int = 16
    OUTCOME_TIMEOUT: float = 30.0


@dataclass(frozen=True)
class ShutdownConstants:
    DRAIN_TIMEOUT: int = 930
    DRAIN_CHECK_INTERVAL: int = 5


TIMEOUTS = CallTimeouts()
REALTIME_WS = RealtimeWsConstants()
AUDIO = AudioConstants()
NOISE_SUPPRESSION = NoiseSuppressionConstants()
LIMITS = CallLimits()
SHUTDOWN = ShutdownConstants()


CALL_VAD_SILENCE_MS = 900
CALL_VAD_SILENCE_EXTENSION_MS = 900
EOU_CLEARLY_UNFINISHED = 0.5
ORPHAN_TRANSCRIPT_WINDOW_MS = 12000


MANUAL_REASK_AFTER_MS = 400
MANUAL_ENDPOINT_SILENCE_MS = 100
MANUAL_MIC_BUFFER_FRAMES = 500
MANUAL_SPEECH_ONSET_MS = 60
MANUAL_MISSED_ENDPOINT_RESCORE_MS = 300
MANUAL_SPECULATIVE_SILENCE_MS = 60
MANUAL_RESUME_AFTER_COMMIT_MS = 500
MANUAL_BARGE_IN_MIN_VOICE_MS = 300
MANUAL_PROVISIONAL_WAIT_MS = 3000
CONTROL_OUTAGE_THRESHOLD = 3
MAX_LENGTH_WARNING_LEAD = 60


def build_vad_config() -> dict:
    return {
        "type": "server_vad",
        "threshold": 0.5,
        "prefix_padding_ms": 300,
        "silence_duration_ms": CALL_VAD_SILENCE_MS,
    }


def eou_rung_thresholds() -> tuple[float, ...]:
    return CONFIG.EOU_RUNG_THRESHOLDS
