from dataclasses import dataclass

from src.config import CONFIG
from src.enums.assistant import VadEngineEnum


@dataclass(frozen=True)
class CallTimeouts:
    PROVIDER_QUIET_DEADLINE: float = 2.0
    MIDSTREAM_STALL_DEADLINE: float = 6.0  # in-flight response with no provider events = the stream died mid-answer
    SESSION_UPDATED_ACK: float = 1.5  # cap on a session.update ack before we drive the response anyway

    END_CALL_MIN_GRACE: float = 3.0  # always wait this long after end_call (captures trailing speech)
    END_CALL_SPEECH_GRACE: float = 3.0  # additional wait after speech stops
    END_CALL_MAX_WAIT: float = 10.0  # cap total wait for end_call grace
    END_CALL_POLL_INTERVAL: float = 0.1  # polling interval during end_call grace
    TELEPHONY_HANGUP_GRACE: float = 5.0  # max wait for audio playback before hangup
    HANGUP_RETRY_DELAY: float = 2.0  # delay between hangup retries
    WEB_HANGUP_GRACE_BUFFER: float = 0.3  # web: extra wait so the client finishes the goodbye before call_ended
    WEB_HANGUP_GRACE: float = 15.0  # web: cap the drain wait (safety against a bad estimate)

    SILENCE_CHECK_INTERVAL: float = 2.0  # how often to check for silence
    IDLE_REENGAGE_LEAD: float = 10.0  # the single check-in lands this long before the silence hangup
    IDLE_REENGAGE_MIN_SILENCE: float = 8.0  # skip the check-in if the timeout is too short to leave room for it
    IDLE_ECHO_TAIL: float = 0.6  # keep the self-speech echo guard up this long after an injected nudge/goodbye ends

    INJECTED_CHUNK_SECONDS: float = 0.5
    INJECTED_PLAYBACK_LEAD: float = 0.2  # stay this far ahead of the browser's playhead so it never underruns mid-clip
    AUDIO_DRAIN_GRACE: float = 0.2  # grace after last audio output
    AUDIO_PLAYBACK_POLL_INTERVAL: float = 0.05  # polling for audio playback

    RUNNING_COST_BROADCAST_INTERVAL: float = 15.0  # throttle the per-turn live-cost recompute+broadcast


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
class CallLimits:
    MAX_CALL_LENGTH: int = 900
    MASTER_FAILSAFE_BUFFER: int = 30
    SILENCE_TIMEOUT: int = 30
    MAX_HANGUP_ATTEMPTS: int = 3
    MAX_TRANSFERS_PER_CALL: int = 3
    MAX_CONSECUTIVE_RECONNECTS: int = 1
    EMPTY_TEXT_RECONNECT_THRESHOLD: int = 2
    RECONNECT_SUMMARY_TURNS: int = 6
    OUTCOME_TIMEOUT: float = 30.0


@dataclass(frozen=True)
class ShutdownConstants:
    DRAIN_TIMEOUT: int = 300  # max wait for calls to drain (5 minutes)
    DRAIN_CHECK_INTERVAL: int = 5  # check active calls every N seconds


TIMEOUTS = CallTimeouts()
REALTIME_WS = RealtimeWsConstants()
AUDIO = AudioConstants()
NOISE_SUPPRESSION = NoiseSuppressionConstants()
LIMITS = CallLimits()
SHUTDOWN = ShutdownConstants()


# Yandex server_vad fires the moment trailing silence exceeds this, so it is a straight trade: felt latency on
# EVERY turn against cutting off a caller who was only thinking. Measured 2026-07-17 on both axes (`make manual M=probe_yandex_endpointing ARGS="--sweep ..."`
# for latency, smart_turn/pause_histogram for the false-cutoff rate over 65 min of real human speech via a real 8k
# path): 700→~800ms felt / 1.30 cutoffs per min of speech; 900→~931ms / 0.57; 1100→~1241ms / 0.21. 900 is the knee —
# 700→900 buys an interruption back for 180ms, 900→1100 costs 861ms for the same because the pause distribution is
# asymptotic past p99=630ms while latency keeps climbing. 931ms also stays under the 1s mark; 1100 does not.
# There is NO adaptive alternative: changing silence_duration_ms INSIDE the trailing silence wedges the VAD permanently
# (`make manual M=probe_yandex_endpointing ARGS="--b4 ..."`). Arming null→server_vad mid-response is a DIFFERENT update and is
# safe, measured 3/3 (`make manual M=check_realtime_conformance ARGS="gaps vad-arm-midflight"`) — the greeting relies on it.
# Re-priced 2026-07-28 (`make manual M=probe_yandex_endpointing ARGS="--sweep ..."`, first-audio median): 900→1088ms, 1100→1282ms, 1400→1560ms. Tolerating a
# 1.3s hesitation needs ~1400 and costs every caller ~470ms — see the think_pause_long tape.
CALL_VAD_SILENCE_MS = 900


# Manual turn-taking (VAD_ENGINE=manual). Measured 2026-08-28 against the real Yandex API
# (`make manual M=probe_yandex_endpointing ARGS="--manual --retry-sweep"`), 5 sessions x 3 turns:
# server_vad@900 mean first-audio 950ms -> manual + re-ask 492ms (median 416, 15/15 answered, 2/15 re-asked).
# Three findings constrain the implementation and none of them is optional:
#   1. Never CHANGE an existing turn_detection value mid-call — value→value wedges the VAD permanently at
#      every lead tested (PROVIDER_FACTS `vad-rearm-value`). Arming null→server_vad is a DIFFERENT update
#      and is measured safe (`vad-arm-midflight`) — the greeting relies on it. Under manual turns we set
#      null once and never touch it again.
#   2. Do NOT await input_audio_buffer.committed before response.create: the ack is lazy (~2.2s) and awaiting it
#      costs +1469ms, worse than the window we are removing. Fire commit+create together; the create is what
#      flushes the buffer (committed then acks in ~95ms).
#   3. Any append while a reply we WANT is in flight wedges that reply permanently — hence the mic gate.
# 400, not 700: measured over a 24-turn soak with barge-ins (`--soak --stall-retry-ms`), where the stall
# rate is 42% — three times the 13% the 3-turn arms saw, so the re-ask threshold sets the MEAN, not a tail.
# 1500ms => 961ms mean (baseline 950, i.e. the whole win eaten); 400ms => 524ms mean, max 907ms.
MANUAL_REASK_AFTER_MS = 400
# Trailing silence that ends a caller turn. Far below CALL_VAD_SILENCE_MS because a premature endpoint here
# costs a DISCARDED generation, not a spoken interruption: the reply is held by the semantic patience gate
# (turn_patience.unfinished_caller_turn) and discarded if the caller resumes.
# 100, not 400: waiting longer costs accuracy AS WELL as latency, because trailing silence is itself
# evidence of completion and swamps the prosody the EOU model reads. Measured via-8k, AUC 0.960 @100ms vs
# 0.914 @400ms. Priced, with the caveat about real line noise, in tests/manual/smart_turn/README.md.
MANUAL_ENDPOINT_SILENCE_MS = 100
# Frames the mic gate may hold. A gate is held for the seconds a reply takes, so this is only reached when
# one is stuck; unbounded it grows ~1 MB/min per telephony call and three times that on the browser leg.
MANUAL_MIC_BUFFER_FRAMES = 500
# Debounce so a single noisy frame cannot open or close a turn.
MANUAL_SPEECH_ONSET_MS = 60
# A missed endpoint re-scores as real silence accumulates: P(complete) converges upward with trailing
# silence (measured 0.03 -> 0.92 by 700-1000ms on dictation pauses), so most misses resolve on a re-score.
# The hard cap is CALL_VAD_SILENCE_MS — a miss is then exactly as slow as today's server_vad, never slower.
MANUAL_MISSED_ENDPOINT_RESCORE_MS = 300
# Trailing silence after which we SPECULATIVELY score the turn, before MANUAL_ENDPOINT_SILENCE_MS confirms it.
# The score is the slowest step on the critical path (measured 86ms in-container, 98% of it session.run), so
# running it inside the debounce window hides most of it from felt latency. A caller who resumes discards the
# verdict. 60, not 40: the model is measurably worse the less trailing silence it sees (`make manual
# M=smart_turn.tune ARGS="--ru-cache-dir ... --silence-sweep"`, n=392 via-8k: AUC 0.935 @40ms / 0.952 @60ms /
# 0.960 @100ms; false-cutoff @0.90 threshold 2.0% / 1.0% / 0.7%). 60 is the knee — 20ms of felt latency buys
# back most of the accuracy, and the patience gate plus the rescore ladder absorb what remains.
MANUAL_SPECULATIVE_SILENCE_MS = 60
MANUAL_RESUME_AFTER_COMMIT_MS = 500


def build_vad_config() -> dict:
    return {
        "type": "server_vad",
        "threshold": 0.5,
        "prefix_padding_ms": 300,
        "silence_duration_ms": CALL_VAD_SILENCE_MS,
    }


SEMANTIC_VAD_EAGERNESS = "medium"


def build_semantic_vad_config() -> dict:
    return {
        "type": "semantic_vad",
        "eagerness": SEMANTIC_VAD_EAGERNESS,
        "create_response": True,
        "interrupt_response": True,
    }


def eou_rung_thresholds() -> tuple[float, ...]:
    return CONFIG.EOU_RUNG_THRESHOLDS


def manual_turns_enabled() -> bool:
    return CONFIG.VAD_ENGINE is VadEngineEnum.MANUAL
