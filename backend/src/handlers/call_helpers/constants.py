from dataclasses import dataclass

MAX_TRANSFERS_PER_CALL = 3
MAX_SESSION_RECONNECTS = 1  # cap mid-call realtime reconnects; past this, end the call gracefully
RECONNECT_SUMMARY_TURNS = 6  # recent caller/assistant turns folded into the resume prompt so the model doesn't restart
EMPTY_TEXT_RECONNECT_THRESHOLD = 2


@dataclass(frozen=True)
class CallTimeouts:
    HANGUP_GRACE_PERIOD: float = 5.0  # max wait for audio playback before hangup
    AUDIO_DRAIN_GRACE: float = 0.2  # grace after last audio output
    GREETING_PLAYBACK_MAX: float = 10.0  # max wait for greeting before enabling VAD
    GREETING_FINAL_GRACE: float = 0.3  # final grace after greeting mark queue empties
    VAD_ENABLE_GRACE: float = 0.5  # grace period before enabling VAD after greeting
    END_CALL_MIN_GRACE: float = 3.0  # always wait this long after end_call (captures trailing speech)
    END_CALL_SPEECH_GRACE: float = 3.0  # additional wait after speech stops
    END_CALL_MAX_WAIT: float = 10.0  # cap total wait for end_call grace
    END_CALL_POLL_INTERVAL: float = 0.1  # polling interval during end_call grace
    SILENCE_CHECK_INTERVAL: float = 2.0  # how often to check for silence
    IDLE_REENGAGE_LEAD: float = 10.0  # the single check-in lands this long before the silence hangup
    IDLE_REENGAGE_MIN_SILENCE: float = 8.0  # skip the check-in if the timeout is too short to leave room for it
    INJECTED_CHUNK_SECONDS: float = 0.5
    INJECTED_PLAYBACK_LEAD: float = 0.2  # stay this far ahead of the browser's playhead so it never underruns mid-clip
    IDLE_ECHO_TAIL: float = 0.6  # keep the self-speech echo guard up this long after an injected nudge/goodbye ends
    POST_SWAP_ACK_TIMEOUT: float = 1.5  # fire the specialist's first reply anyway if the swap's session.updated is slow
    RUNNING_COST_BROADCAST_INTERVAL: float = 15.0  # throttle the per-turn live-cost recompute+broadcast
    MASTER_FAILSAFE_BUFFER: int = 30  # extra seconds for emergency kill
    HANGUP_RETRY_DELAY: float = 2.0  # delay between hangup retries
    SESSION_INIT_WAIT: float = 0.2  # wait for session init before sending messages
    MARK_QUEUE_POLL_INTERVAL: float = 0.1  # polling when waiting for mark queue
    AUDIO_PLAYBACK_POLL_INTERVAL: float = 0.05  # polling for audio playback
    WEB_PLAYBACK_DRAIN_BUFFER: float = 0.3  # web: extra wait so the client finishes the goodbye before call_ended
    WEB_PLAYBACK_DRAIN_MAX: float = 15.0  # web: cap the drain wait (safety against a bad estimate)


@dataclass(frozen=True)
class RealtimeWsConstants:
    OPEN_TIMEOUT: float = 10.0  # cap TLS+handshake so an unreachable provider fails fast
    PING_INTERVAL: float = 20.0  # keepalive ping cadence
    PING_TIMEOUT: float = 20.0  # drop a wedged socket if no pong (≈40s worst-case detection)
    CLOSE_TIMEOUT: float = 5.0  # cap graceful-close wait
    CONNECT_ATTEMPTS: int = 3  # session-open tries — the carrier leg is already answered and billing
    CONNECT_RETRY_BACKOFF: float = 0.5  # seconds, linear per attempt


@dataclass(frozen=True)
class AudioConstants:
    SAMPLE_RATE: int = 8000  # 8kHz for telephony
    FRAME_BYTES: int = 320  # 20ms @ 8kHz, 16-bit mono
    SHUTDOWN_TIMEOUT: float = 30.0  # max wait for audio thread shutdown
    RECORDER_POLL_INTERVAL: float = 0.005  # polling interval for call recorder thread
    OFFSET_REWIND_MS: int = 500  # rewind transcript offset to compensate for VAD/network lookahead
    MP3_OUTPUT_SAMPLE_RATE: int = 48000  # upsample for better MP3 quality
    MP3_BITRATE: str = "192k"  # CBR bitrate (VBR breaks duration when piping)
    WAVEFORM_PEAKS: int = 200  # default number of waveform peaks stored for recorded calls


@dataclass(frozen=True)
class NoiseSuppressionConstants:
    LEVEL: int = 2  # 0=off..4=max (clamped); L2 = real-STT sweet spot, L4 over-suppresses
    AUTO_GAIN_DBFS: int = 0  # 0=AGC off; >0 lifts quiet callers — A/B before enabling
    RATE: int = 16000  # webrtc-noise-gain is fixed at 16k mono
    CHUNK_BYTES: int = 320  # 10 ms of 16-bit mono @16k — the APM's required frame size


@dataclass(frozen=True)
class AnalysisTimeouts:
    OUTCOME_TIMEOUT: float = 30.0  # max wait for outcome LLM call


@dataclass(frozen=True)
class CallLimits:
    MAX_HANGUP_ATTEMPTS: int = 3
    MAX_CALL_LENGTH: int = 900
    SILENCE_TIMEOUT: int = 30


@dataclass(frozen=True)
class DTMFConstants:
    TERMINATION_CHAR: str = "#"
    VALID_CHARS: str = "0123456789*#"


@dataclass(frozen=True)
class ShutdownConstants:
    DRAIN_TIMEOUT: int = 300  # max wait for calls to drain (5 minutes)
    DRAIN_CHECK_INTERVAL: int = 5  # check active calls every N seconds


TIMEOUTS = CallTimeouts()
REALTIME_WS = RealtimeWsConstants()
AUDIO = AudioConstants()
NOISE_SUPPRESSION = NoiseSuppressionConstants()
ANALYSIS = AnalysisTimeouts()
LIMITS = CallLimits()
DTMF = DTMFConstants()
SHUTDOWN = ShutdownConstants()


# Yandex server_vad fires the moment trailing silence exceeds this, so it is a straight trade: felt latency on
# EVERY turn against cutting off a caller who was only thinking. Measured 2026-07-17 on both axes (`make manual M=probe_yandex_endpointing ARGS="--sweep ..."`
# for latency, smart_turn/pause_histogram for the false-cutoff rate over 65 min of real human speech via a real 8k
# path): 700→~800ms felt / 1.30 cutoffs per min of speech; 900→~931ms / 0.57; 1100→~1241ms / 0.21. 900 is the knee —
# 700→900 buys an interruption back for 180ms, 900→1100 costs 861ms for the same because the pause distribution is
# asymptotic past p99=630ms while latency keeps climbing. 931ms also stays under the 1s mark; 1100 does not.
# There is NO adaptive alternative: any mid-call turn_detection update permanently wedges the session (`make manual M=probe_yandex_endpointing ARGS="--b4 ..."`).
# Re-priced 2026-07-28 (`make manual M=probe_yandex_endpointing ARGS="--sweep ..."`, first-audio median): 900→1088ms, 1100→1282ms, 1400→1560ms. Tolerating a
# 1.3s hesitation needs ~1400 and costs every caller ~470ms — see the think_pause_long tape.
CALL_VAD_SILENCE_MS = 900


def build_vad_config() -> dict:
    return {
        "type": "server_vad",
        "threshold": 0.5,
        "prefix_padding_ms": 300,
        "silence_duration_ms": CALL_VAD_SILENCE_MS,
    }
