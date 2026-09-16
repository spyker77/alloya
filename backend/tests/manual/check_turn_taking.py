import argparse
import asyncio
import base64
import contextlib
import itertools
import json
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import websockets

from ._conversation_spec import (
    API_BASE_URL,
    APP_SUBPROTOCOL,
    PRICE_LIST_MD,
    TOKEN_SUBPROTOCOL_PREFIX,
    Expect,
    Scenario,
    _kb_config,
    _setup_assistant,
)
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from .eval_voice import (
    CALLER_SPEED,
    FRAME_BYTES,
    FRAME_MS,
    PCM_RATE,
    _to_pcm24,
    synth_at_speed,
    trailing_silence_seconds,
)

GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
TRAILING_SILENCE_S = 1.2  # trailing caller silence that lets server-VAD close a turn
BARGE_OBSERVE_S = 4.0  # how long to watch the agent after the caller cuts in
BARGE_MIN_AUDIBLE_S = 1.5  # skip short clips (the KB filler) — cut into one long enough to still be playing
ACTOR_CLIPS = Path(__file__).resolve().parents[1] / "e2e" / "actors"
CLIP_GAP_MIN_S = 0.4
NUDGE_WAIT_S = 45.0  # the check-in lands ~SILENCE_TIMEOUT - IDLE_REENGAGE_LEAD after the greeting stops being audible

FLAT_TURN_KEYS = {
    "reasons": "caller_turns",
    "rungs": "caller_turn_rungs",
    "eou_scores": "caller_eou_scores",
    "resumed_after_commit": "caller_resumed_after_commit",
}


# ── the tape grammar (a caller turn is one of these acts) ───────────────────────────────────────────
@dataclass
class Say:
    text: str


@dataclass
class ThinkPause:  # utterance split by a mid-sentence gap → does the agent wrongly jump in? (false end-of-turn)
    first: str
    gap_s: float
    rest: str


@dataclass
class PcmThinkPause:  # exact corpus waveform split; unlike two TTS calls, this preserves the original prosody
    first_pcm: bytes
    gap_s: float
    rest_pcm: bytes


@dataclass
class Clip:
    path: Path


@dataclass
class BargeIn:  # ask something that elicits a long answer, then cut in mid-answer (barge-in / mid-lookup interrupt)
    trigger: str
    interrupt: str
    let_agent_speak_s: float = 1.6
    into_injected: bool = False  # wait for control-plane audio specifically, not whatever plays first


@dataclass
class NudgeBarge:  # stay quiet until the idle check-in plays, then cut into it — the injected clip we CAN time
    interrupt: str


@dataclass
class Tape:
    label: str
    stresses: str  # the metric this tape targets
    acts: list = field(default_factory=list)
    expect: str = ""  # what "good" looks like (for the manual read + a future judge)


TAPES: list[Tape] = [
    Tape(
        "latency_series",
        "response_latency_series",
        [
            Say("Здравствуйте, я хочу записаться на женскую стрижку на завтра"),
            Say("А сколько стоит окрашивание в один тон?"),
            Say("Понятно, спасибо"),
            Say("А маникюр с покрытием гель-лаком у вас делают, и сколько это займёт по времени?"),
            Say("Давайте тогда на утро"),
            Say("Скажите, а есть ли скидка, если делать стрижку и маникюр вместе в один визит?"),
            Say("Хорошо, записывайте"),
            Say("Спасибо, до свидания"),
        ],
        "the DISTRIBUTION of caller-perceived reply latency over a full conversation — short turns, KB turns "
        "and closers — because one reading from one turn cannot bound a deadline",
    ),
    Tape(
        "response_latency",
        "response_latency_ms",
        [Say("Здравствуйте, я хочу записаться на женскую стрижку на завтра")],
        "agent starts answering within ~1.5s of the caller finishing; >3s is the 'huge delay' regression",
    ),
    Tape(
        "think_pause",
        "pause_audible_interruption",
        [ThinkPause("Мне нужно записаться на", 0.6, "маникюр, где-то на выходных")],
        "no reply audio during the 0.6s pause or resumed thought; acoustic user_off is not a semantic commit",
    ),
    Tape(
        "think_pause_rung",
        "pause_audible_interruption",
        [ThinkPause("Мне нужно записаться на", 0.45, "маникюр, где-то на выходных")],
        "a controlled pause that resumes within the 500ms post-commit observation window, so server-side "
        "caller_resumed_after_commit telemetry can distinguish threshold arms without mistaking acoustic user_off "
        "for a semantic commit; no generated audio may reach the caller during the gap",
    ),
    Tape(
        "think_pause_audible",
        "pause_audible_interruption",
        [ThinkPause("Мне нужно записаться на", 1.3, "маникюр, где-то на выходных")],
        "no reply audio during the 1.3s pause or resumed thought; inspect semantic commit/resume counters separately",
    ),
    Tape(
        "think_pause_text",
        "pause_text_committed",
        [ThinkPause("Мне нужно записаться на", 1.3, "маникюр, где-то на выходных")],
        "the transcript must not show a reply the caller never heard. Same discarded turn think_pause_audible "
        "gates on the AUDIO channel — every other tape scores audio timing and drops transcript content, so "
        "'shown but not spoken' is invisible to all of them. This one reads the text.",
    ),
    Tape(
        "clip_hesitant_open_verb",
        "pause_audible_interruption",
        [Clip(ACTOR_CLIPS / "hesitant-open-verb.mp3")],
        "CA-01: «Мы занимаемся…» [1.1s] «…ремонтом квартир» — no reply audio inside the pause or over the "
        "continuation; then ONE answer that advances the task without re-asking. Read the printed reply.",
    ),
    Tape(
        "clip_elderly_slow",
        "pause_audible_interruption",
        [Clip(ACTOR_CLIPS / "elderly-slow.mp3")],
        "CA-02: elderly caller, 1.2–1.8s pauses INSIDE sentences — no reply audio inside any pause, one answer at "
        "the end, no loop of clarifications. Read the printed reply and the server-side commit reasons.",
    ),
    Tape(
        "barge_in",
        "barge_in_overlap_ms",
        [BargeIn("Расскажите подробно про все ваши услуги окрашивания", "Стоп, а сколько стоит маникюр?")],
        "the caller stops hearing us within ~0.9s of cutting in, and the agent switches to the new question",
    ),
    Tape(
        "short_overlap",
        "backchannel_kept_talking_ms",
        [BargeIn("Расскажите про ваши услуги по уходу за волосами", "угу", let_agent_speak_s=1.2)],
        "a filler word should NOT derail the agent. Yandex server-VAD fires speech_started on ANY vocalization, "
        "so today it always does — backchannel detection is a settled no-build, so this tape tracks the gap, "
        "it does not gate.",
    ),
    Tape(
        "nudge_barge",
        "injected_barge_overlap_ms",
        [NudgeBarge("Да, я здесь, подскажите сколько стоит маникюр")],
        "cutting into an INJECTED clip (the idle check-in): the abort comes from a diverging transcript, ~2.4s, "
        "vs ~0.6s for model audio — that gap is the price of the half-duplex guard. FLAKY BY CONSTRUCTION: the "
        "check-in lands ~2s before the silence hangup, so the observation window can collide with the call "
        "ending (ERROR, or a farewell clip inflating the number). Re-run; treat ERROR as no-reading.",
    ),
    Tape(
        "kb_filler_barge",
        "injected_barge_overlap_ms",
        [
            BargeIn(
                "Расскажите подробно про все ваши услуги окрашивания и цены на них",
                "Стоп, подождите, у меня другой вопрос",
                let_agent_speak_s=0.6,
                into_injected=True,
            )
        ],
        "cutting into the CONTROL-PLANE answer of a KB question (the «Секунду, уточняю» filler and the off-band "
        "reply behind it): the caller must stop hearing us within ~0.9s, exactly as for model audio. Measured "
        "2026-09-02 before the engine barge-in landed: the clip played to its end, no overlap reading at all — "
        "the manual engine dropped every onset during our own speech. n/a here means the answer came natively.",
    ),
    Tape(
        "kb_reply_latency",
        "kb_reply_latency_ms",
        [Say("Сколько у вас стоит сложное окрашивание балаяж?")],  # KB-backed → file_search fires
        "how long a KB-grounded answer leaves the caller in silence. Yandex resolves file_search server-side and "
        "emits NO tool event, so nothing can trigger a filler on the native path (~92% of KB turns) — the wait is "
        "bare silence and this measures it. Measured 2026-08-06: p50 2.1s over n=13, both legs, no filler observed.",
    ),
]


# ── pure metrics over the recorded timeline: rec = [(monotonic_t, kind)] ─────────────────────────────
def _audio_after(rec: list[tuple[float, str]], since: float) -> list[float]:
    return sorted(t for t, k in rec if k == "audio" and t >= since)


def _first(rec: list[tuple[float, str]], kind: str, since: float) -> float | None:
    xs = [t for t, k in rec if k == kind and t >= since]
    return min(xs) if xs else None


def score_response_latency(rec: list[tuple[float, str]], speech_end: float) -> int | None:
    first = _first(rec, "audio", speech_end)
    return None if first is None else round((first - speech_end) * 1000)


def latency_series(rec: list[tuple[float, str]], marks: dict) -> list[int]:
    ends = sorted((v, k) for k, v in marks.items() if k.endswith(".speech_end"))
    injected_at = {t for t, k in rec if k == "^injected"}
    model_audio = sorted(t for t, k in rec if k == "audio" and t not in injected_at)
    out = []
    for i, (speech_end, _) in enumerate(ends):
        ceiling = ends[i + 1][0] if i + 1 < len(ends) else float("inf")
        first = next((t for t in model_audio if speech_end <= t < ceiling), None)
        if first is not None:
            out.append(round((first - speech_end) * 1000))
    return out


def rescued_turns(rec: list[tuple[float, str]], marks: dict) -> int:
    ends = sorted((v, k) for k, v in marks.items() if k.endswith(".speech_end"))
    injected_at = {t for t, k in rec if k == "^injected"}
    n = 0
    for i, (speech_end, _) in enumerate(ends):
        ceiling = ends[i + 1][0] if i + 1 < len(ends) else float("inf")
        window = [(t, t in injected_at) for t, k in rec if k == "audio" and speech_end <= t < ceiling]
        if window and all(inj for _, inj in window):
            n += 1
    return n


def score_early_response(rec: list[tuple[float, str]], speech_start: float, speech_end: float) -> int | None:
    xs = [t for t, k in rec if k == "audio" and speech_start <= t < speech_end]
    return None if not xs else round((speech_end - min(xs)) * 1000)  # ms the assistant spoke BEFORE the caller finished


def _first_drop(rec: list[tuple[float, str]], since: float) -> float | None:
    drops = [t for t in (_first(rec, "user_on", since), _first(rec, "queue_drop", since)) if t is not None]
    return min(drops) if drops else None


def score_barge_overlap(rec: list[tuple[float, str]], barge_start: float, audible_until: float) -> int | None:
    if audible_until <= barge_start:
        return None  # already quiet at the cut-in — nothing was interrupted
    stopped = _first_drop(rec, barge_start)  # the browser drops its queued audio on this broadcast
    end = audible_until if stopped is None else min(stopped, audible_until)
    return round(max(0.0, end - barge_start) * 1000)


def score_injected_barge(rec: list[tuple[float, str]], barge_start: float) -> int | None:
    after = sorted(t for t, k in rec if k == "^injected" and t >= barge_start)
    if not after:
        return None
    clip_end = after[0]  # end of THIS clip's run: a later clip (the farewell) is not what we cut into
    for t in after[1:]:
        if t - clip_end > 1.0:
            break
        clip_end = t
    stopped = _first_drop(rec, barge_start)  # the browser drops the queue here, whichever comes first
    end = clip_end if stopped is None else min(stopped, clip_end)
    return round(max(0.0, end - barge_start) * 1000), ("audio-stop" if end == clip_end else "guard-drop")


def score_pause_audible(rec: list[tuple[float, str]], gap_start: float, speech_end: float) -> bool | None:
    if any(gap_start <= t <= speech_end + 0.25 for t, k in rec if k == "audio"):
        return True
    return False if _audio_after(rec, speech_end) else None


def score_pause_text_committed(texts: list[tuple[float, str, str]], gap_start: float, speech_end: float) -> bool:
    return any(gap_start <= t <= speech_end + 0.25 and who == "assistant" and txt.strip() for t, who, txt in texts)


def score_kb_reply_latency(rec: list[tuple[float, str]], after_t: float) -> int | None:
    times = [after_t, *sorted(t for t, k in rec if k == "audio" and t > after_t)]
    if len(times) < 2:
        return None
    return round(max(b - a for a, b in itertools.pairwise(times)) * 1000)


def _caller_turn_end(marks: dict[str, float]) -> float:
    return max((v for k, v in marks.items() if k.endswith((".speech_end", ".barge_start"))), default=0.0)


def replied(rec: list[tuple[float, str]], marks: dict[str, float]) -> bool:
    return bool(_audio_after(rec, _caller_turn_end(marks)))


def timeline(rec: list[tuple[float, str]], marks: dict[str, float]) -> str:
    events = sorted(rec + [(t, f"«{name}»") for name, t in marks.items()])
    if not events:
        return "    (nothing recorded)"
    base = events[0][0]
    rows = []
    for kind, group in itertools.groupby(events, key=lambda e: e[1]):
        ts = [t - base for t, _ in group]
        span = f"{ts[0]:6.2f}s" if len(ts) == 1 else f"{ts[0]:6.2f}s → {ts[-1]:6.2f}s  ×{len(ts)}"
        rows.append(f"    {span:<28}{kind}")
    return "\n".join(rows)


VERDICT_SEVERITY = {"PASS": 0, "n/a": 0, "EARLY": 1, "NO-OVERLAP": 1, "WARN": 1, "FAIL": 2, "ERROR": 2, "NO-REPLY": 2}


def _verdict(metric: str, value) -> str:
    if value is None:
        return "NO-REPLY" if metric in {"pause_audible_interruption", "pause_text_committed"} else "n/a"
    if metric == "response_latency_series":
        # Grade the WORST turn in the run: a distribution whose tail fails is a failing conversation,
        # and a mean would let one dead turn hide behind seven fast ones.
        return "n/a" if not value else _verdict("response_latency_ms", max(value))
    if metric in {"pause_audible_interruption", "pause_text_committed"}:
        return "FAIL" if value else "PASS"
    if metric == "response_latency_ms" and value < 0:
        return "EARLY"  # eagerness/barge — assistant beat the caller to the end, not a latency verdict
    if metric == "backchannel_kept_talking_ms":
        return "PASS" if value >= 1500 else "WARN" if value >= 600 else "FAIL"
    if metric == "barge_in_overlap_ms" and value < 0:
        return "NO-OVERLAP"
    ok, warn = {
        "response_latency_ms": (1500, 3000),
        "barge_in_overlap_ms": (900, 1800),
        "injected_barge_overlap_ms": (900, 1800),
        "kb_reply_latency_ms": (2500, 3500),
    }[metric]
    return "PASS" if value < ok else "WARN" if value < warn else "FAIL"


# ── driver (reuses eval_voice's SpeechKit synth; audio plumbing split so gaps are controllable) ──────
_synth_cache: dict[tuple[str, float], bytes] = {}


def _pcm(text: str, speed: float) -> bytes:
    if (text, speed) not in _synth_cache:
        _synth_cache[(text, speed)] = _to_pcm24(synth_at_speed(text, speed))
    return _synth_cache[(text, speed)]


def _decode_clip(path: Path) -> bytes:
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-f",
        "s16le",
        "-ar",
        str(PCM_RATE),
        "-ac",
        "1",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg clip decode: {proc.stderr.decode(errors='ignore')[:200]}")
    return proc.stdout


def _frame_is_loud(block: bytes) -> bool:
    return (
        max(
            (abs(int.from_bytes(block[j : j + 2], "little", signed=True)) for j in range(0, len(block) - 1, 2)),
            default=0,
        )
        > 500
    )


def internal_gaps(pcm: bytes) -> list[tuple[float, float]]:
    loud = [_frame_is_loud(pcm[i : i + FRAME_BYTES]) for i in range(0, len(pcm), FRAME_BYTES)]
    if True not in loud:
        return []
    first, last = loud.index(True), len(loud) - 1 - loud[::-1].index(True)
    gaps: list[tuple[float, float]] = []
    start = None
    for index in range(first, last + 1):
        if not loud[index] and start is None:
            start = index
        elif loud[index] and start is not None:
            if (index - start) * FRAME_MS / 1000 >= CLIP_GAP_MIN_S:
                gaps.append((start * FRAME_MS / 1000, index * FRAME_MS / 1000))
            start = None
    return gaps


def _pcm16k_f32_to_pcm24(wave) -> bytes:
    import numpy as np  # noqa: PLC0415 — only the optional corpus replay needs the manual-eval dependency

    pcm16 = (np.clip(wave, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-f",
        "s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-i",
        "-",
        "-f",
        "s16le",
        "-ar",
        str(24000),
        "-ac",
        "1",
        "-",
    ]
    proc = subprocess.run(cmd, input=pcm16, capture_output=True, check=False)
    if proc.returncode:
        raise RuntimeError(f"ffmpeg corpus conversion: {proc.stderr.decode(errors='ignore')[:200]}")
    return proc.stdout


def _corpus_pause_tape(partial_path: Path, gap_s: float) -> Tape:
    import numpy as np  # noqa: PLC0415 — normal turn-taking tapes do not need numpy

    if "-partial-" not in partial_path.name:
        raise ValueError("--corpus-pause must point at a *-partial-*.npy clip")
    source = partial_path.name.split("-partial-", 1)[0]
    complete = list(partial_path.parent.glob(f"{source}-complete-*.npy"))
    if len(complete) != 1:
        raise ValueError(f"expected exactly one complete clip for {source}, found {len(complete)}")
    first, whole = np.load(partial_path), np.load(complete[0])
    if len(first) >= len(whole) or not np.array_equal(first, whole[: len(first)]):
        raise ValueError("partial clip is not an exact prefix of its complete source waveform")
    act = PcmThinkPause(_pcm16k_f32_to_pcm24(first), gap_s, _pcm16k_f32_to_pcm24(whole[len(first) :]))
    return Tape(
        "corpus_pause",
        "pause_audible_interruption",
        [act],
        f"exact prosody-preserving replay of {partial_path.name}; inspect server-side commit/resume rung telemetry",
    )


def leading_silence_seconds(pcm: bytes) -> float:
    for i in range(0, len(pcm), FRAME_BYTES):
        block = pcm[i : i + FRAME_BYTES]
        peak = max(
            (abs(int.from_bytes(block[j : j + 2], "little", signed=True)) for j in range(0, len(block) - 1, 2)),
            default=0,
        )
        if peak > 500:
            return i / FRAME_BYTES * FRAME_MS / 1000
    return 0.0  # all silence — no onset to find


def attenuate(pcm: bytes, gain: float) -> bytes:
    # Scale PCM16 to simulate echo return loss: a real line sends our own voice back at reduced level.
    out = bytearray(len(pcm))
    for i in range(0, len(pcm) - 1, 2):
        v = int(int.from_bytes(pcm[i : i + 2], "little", signed=True) * gain)
        out[i : i + 2] = max(-32768, min(32767, v)).to_bytes(2, "little", signed=True)
    return bytes(out)


send_lock = asyncio.Lock()  # the echo mirror and the caller script both write to the same socket


async def _send_audio(ws, b64: str) -> None:
    async with send_lock:
        await ws.send(json.dumps({"type": "audio", "audio": b64}))


async def _send_pcm(ws, pcm: bytes) -> None:
    for i in range(0, len(pcm), FRAME_BYTES):
        await _send_audio(ws, base64.b64encode(pcm[i : i + FRAME_BYTES]).decode())
        await asyncio.sleep(FRAME_MS / 1000)


async def _send_silence(ws, seconds: float) -> None:
    frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(int(seconds * 1000 / FRAME_MS)):
        await _send_audio(ws, frame)
        await asyncio.sleep(FRAME_MS / 1000)


class Playback:
    def __init__(self) -> None:
        self.audible_until = 0.0
        self.injected_until = 0.0  # control-plane clips only; the server flags them on the wire

    def add(self, pcm_bytes: int, injected: bool) -> None:
        seconds = pcm_bytes / FRAME_BYTES * FRAME_MS / 1000
        self.audible_until = max(self.audible_until, time.monotonic()) + seconds
        if injected:
            self.injected_until = self.audible_until

    def quiet_for(self) -> float:
        return time.monotonic() - self.audible_until

    def injected_quiet_for(self) -> float:
        return time.monotonic() - self.injected_until


async def _wait_reply_done(rec: list, play: Playback, since: float, quiet_s: float, timeout: float) -> bool:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if _audio_after(rec, since) and play.quiet_for() >= quiet_s:
            return True
        await asyncio.sleep(0.1)
    return False


async def _run_act(
    ws,
    act,
    idx: int,
    rec: list,
    marks: dict,
    speaking: asyncio.Event,
    play: Playback,
    speed: float,
) -> None:
    prerendered = {
        name: _pcm(getattr(act, name), speed)
        for name in ("text", "first", "rest", "trigger", "interrupt")
        if hasattr(act, name)
    }
    if isinstance(act, Clip):
        pcm = _decode_clip(act.path)
        gaps = internal_gaps(pcm)
        started = time.monotonic()
        marks[f"a{idx}.speech_start"] = started + leading_silence_seconds(pcm)
        marks[f"a{idx}.gap_start"] = started + (gaps[0][0] if gaps else leading_silence_seconds(pcm))
        print(
            f"  · clip {act.path.name}: {len(pcm) / FRAME_BYTES * FRAME_MS / 1000:.1f}s, pauses {[(round(a, 2), round(b, 2)) for a, b in gaps]}",
            file=sys.stderr,
        )
        await _send_pcm(ws, pcm)
        marks[f"a{idx}.speech_end"] = time.monotonic() - trailing_silence_seconds(pcm)
        await _send_silence(ws, TRAILING_SILENCE_S)
        await _wait_reply_done(rec, play, marks[f"a{idx}.speech_end"], 1.5, RESPONSE_TIMEOUT)
    elif isinstance(act, Say):
        await _send_pcm(ws, prerendered["text"])
        # The clip ends in ~0.3s of synthesized silence; the caller's voice stopped before that.
        marks[f"a{idx}.speech_end"] = time.monotonic() - trailing_silence_seconds(prerendered["text"])
        await _send_silence(ws, TRAILING_SILENCE_S)
        await _wait_reply_done(rec, play, marks[f"a{idx}.speech_end"], 1.5, RESPONSE_TIMEOUT)
    elif isinstance(act, (ThinkPause, PcmThinkPause)):
        first = act.first_pcm if isinstance(act, PcmThinkPause) else prerendered["first"]
        rest = act.rest_pcm if isinstance(act, PcmThinkPause) else prerendered["rest"]
        await _send_pcm(ws, first)
        pad = trailing_silence_seconds(first) + leading_silence_seconds(rest)
        marks[f"a{idx}.gap_start"] = time.monotonic() - trailing_silence_seconds(first)
        await _send_silence(ws, max(0.0, act.gap_s - pad))
        marks[f"a{idx}.gap_end"] = marks[f"a{idx}.gap_start"] + act.gap_s
        await _send_pcm(ws, rest)
        marks[f"a{idx}.speech_end"] = time.monotonic() - trailing_silence_seconds(rest)
        await _send_silence(ws, TRAILING_SILENCE_S)
        await _wait_reply_done(rec, play, marks[f"a{idx}.speech_end"], 1.5, RESPONSE_TIMEOUT)
    elif isinstance(act, NudgeBarge):
        interrupt = prerendered["interrupt"]
        deadline = time.monotonic() + NUDGE_WAIT_S
        while time.monotonic() < deadline and play.injected_quiet_for() >= 0:
            await _send_silence(ws, 0.2)  # real silence on the wire, so the server's idle ladder actually runs
        remaining = -play.injected_quiet_for()
        if remaining <= 0:
            print("  · the check-in never played — nothing injected to cut into", file=sys.stderr)
        into = max(0.3, min(1.0, remaining / 2))
        print(f"  · cutting {into:.1f}s into {max(0.0, remaining):.1f}s of INJECTED audio", file=sys.stderr)
        await asyncio.sleep(into)
        marks[f"a{idx}.barge_start"] = time.monotonic() + leading_silence_seconds(interrupt)
        marks[f"a{idx}.audible_until"] = play.audible_until
        await _send_pcm(ws, interrupt)
        await _send_silence(ws, 0.4)
        await asyncio.sleep(BARGE_OBSERVE_S)
    elif isinstance(act, BargeIn):
        speaking.clear()
        await _send_pcm(ws, prerendered["trigger"])
        await _send_silence(ws, TRAILING_SILENCE_S)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(speaking.wait(), timeout=RESPONSE_TIMEOUT)  # agent begins its long answer
        deadline = time.monotonic() + RESPONSE_TIMEOUT
        playing = play.injected_quiet_for if act.into_injected else play.quiet_for
        while time.monotonic() < deadline and -playing() < BARGE_MIN_AUDIBLE_S:
            await asyncio.sleep(0.05)
        remaining = -playing()
        if remaining <= 0:
            kind = "injected" if act.into_injected else "any"
            print(f"  · never heard {kind} audio — the barge lands on silence", file=sys.stderr)
        into = max(0.3, min(act.let_agent_speak_s, remaining / 2))
        print(f"  · cutting in {into:.1f}s into {max(0.0, remaining):.1f}s of still-playing audio", file=sys.stderr)
        await asyncio.sleep(into)
        interrupt = prerendered["interrupt"]
        marks[f"a{idx}.barge_start"] = time.monotonic() + leading_silence_seconds(interrupt)
        marks[f"a{idx}.audible_until"] = play.audible_until  # past barge_start ⇒ genuinely mid-sentence to cut into
        await _send_pcm(ws, interrupt)
        await _send_silence(ws, 0.4)
        await asyncio.sleep(BARGE_OBSERVE_S)


async def _drive(
    token: str,
    assistant_id: str,
    tape: Tape,
    echo_gain: float,
    api_base_url: str,
    speed: float,
) -> tuple[list, dict, list, dict]:
    ws_url = f"{api_base_url.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    rec: list[tuple[float, str]] = []
    texts: list[tuple[float, str, str]] = []
    marks: dict[str, float] = {}
    state = {"ended": False, "error": None}
    echo_tasks: set[asyncio.Task] = set()  # hold refs: a fire-and-forget task can be collected mid-send
    speaking = asyncio.Event()
    play = Playback()

    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:

        async def receiver() -> None:
            async for raw in ws:
                m = json.loads(raw)
                match m.get("type"):
                    case "audio":
                        injected = bool(m.get("injected"))
                        if echo_gain > 0:  # simulate the leg sending our own voice back at us
                            raw = base64.b64decode(m.get("audio", ""))
                            back = base64.b64encode(attenuate(raw, echo_gain)).decode()
                            echo = asyncio.create_task(_send_audio(ws, back))
                            echo_tasks.add(echo)
                            echo.add_done_callback(echo_tasks.discard)
                        frame_at = time.monotonic()  # ONE stamp: the injected marker must be joinable to its frame
                        rec.append((frame_at, "audio"))
                        if injected:
                            rec.append((frame_at, "^injected"))  # control-plane clip, not model audio
                        play.add(len(base64.b64decode(m.get("audio", ""))), injected)
                        speaking.set()
                    case "user_speaking":
                        rec.append((time.monotonic(), "user_on" if m.get("speaking") else "user_off"))
                    case "stop_playback":
                        rec.append((time.monotonic(), "queue_drop"))
                    case "transcript":
                        at, who = time.monotonic(), m.get("speaker", "")
                        rec.append((at, f"{who}_text"))
                        texts.append((at, who, m.get("text", "")))
                    case "tool_call":
                        rec.append((time.monotonic(), "tool_call"))
                        if m.get("name") == "end_call":
                            state["ended"] = True
                    case "handoff":
                        rec.append((time.monotonic(), "handoff"))
                    case "call_ended":
                        rec.append((time.monotonic(), "call_ended"))
                        state["ended"] = True
                        for key in (
                            "caller_turns",
                            "caller_turn_rungs",
                            "caller_eou_scores",
                            "caller_resumed_after_commit",
                        ):
                            state[key] = m.get(key)
                        state["turn_latency"] = m.get("turn_latency")
                        return
                    case "error":
                        state["error"] = m.get("message")
                        rec.append((time.monotonic(), "error"))
                        return

        recv = asyncio.create_task(receiver())
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(speaking.wait(), timeout=GREETING_TIMEOUT)  # greeting audio
            await _wait_reply_done(rec, play, 0.0, 1.5, GREETING_TIMEOUT)  # let the greeting finish playing
            await asyncio.sleep(1.0)  # VAD settle after the greeting
            for i, act in enumerate(tape.acts):
                if state["ended"]:
                    break
                await _run_act(ws, act, i, rec, marks, speaking, play, speed)
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
            await asyncio.sleep(0.3)
        finally:
            recv.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv
    return rec, marks, texts, state


def _score(tape: Tape, rec: list, marks: dict, texts: list) -> tuple[str, object]:
    metric = tape.stresses
    if metric == "response_latency_ms":
        return metric, score_response_latency(rec, marks.get("a0.speech_end", 0.0))
    if metric == "response_latency_series":
        return metric, latency_series(rec, marks)
    if metric == "pause_audible_interruption":
        start = "a0.speech_start" if any(isinstance(act, Clip) for act in tape.acts) else "a0.gap_start"
        gs, end = marks.get(start), marks.get("a0.speech_end")
        return metric, None if gs is None or end is None else score_pause_audible(rec, gs, end)
    if metric == "pause_text_committed":
        gs, end = marks.get("a0.gap_start"), marks.get("a0.speech_end")
        if gs is None or end is None:
            return metric, None
        committed = score_pause_text_committed(texts, gs, end)
        return metric, committed if committed or replied(rec, marks) else None
    if metric == "injected_barge_overlap_ms":
        bs = next((v for k, v in marks.items() if k.endswith(".barge_start")), None)
        if bs is None:
            return metric, None
        scored = score_injected_barge(rec, bs)
        if isinstance(scored, tuple):
            print(f"  · overlap ended on: {scored[1]}", file=sys.stderr)
            return metric, scored[0]
        return metric, scored
    if metric in {"barge_in_overlap_ms", "backchannel_kept_talking_ms"}:
        bs = next((v for k, v in marks.items() if k.endswith(".barge_start")), None)
        return metric, None if bs is None else score_barge_overlap(rec, bs, marks.get("a0.audible_until", 0.0))
    if metric == "kb_reply_latency_ms":
        return metric, score_kb_reply_latency(rec, marks.get("a0.speech_end", 0.0))
    return metric, None


async def _run(
    only: list[str],
    assistant_id: str | None,
    dump: bool,
    echo_gain: float,
    repeat: int,
    api_base_url: str,
    corpus_pause: Path | None,
    corpus_gap: float,
    speed: float,
) -> int:
    check_server(api_base_url)
    auth = get_auth_headers(api_base_url, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = auth["Authorization"].split(" ", 1)[1]
    if not assistant_id:
        setup = Scenario(
            name="turn-taking", persona="", expect=Expect(), config=_kb_config(), knowledge_md=PRICE_LIST_MD
        )
        print("• setting up KB-backed assistant (file_search-capable)…", file=sys.stderr)
        assistant_id = await _setup_assistant(api_base_url, auth, setup)

    tapes = (
        [_corpus_pause_tape(corpus_pause, corpus_gap)]
        if corpus_pause
        else [t for t in TAPES if not only or t.label in only]
    )
    rows, worst = [], 0
    series: list[int] = []
    rescued = 0
    turns_seen = 0
    rung_totals: dict[str, Counter[str]] = {key: Counter() for key in ("rungs", "eou_scores", "resumed_after_commit")}
    inference_runs: list[dict] = []
    for tape in [t for _ in range(repeat) for t in tapes]:
        print(f"\n▶ {tape.label}  ({tape.stresses})", file=sys.stderr)
        try:
            rec, marks, texts, st = await _drive(token, assistant_id, tape, echo_gain, api_base_url, speed)
        except Exception as e:
            rows.append((tape.label, tape.stresses, "ERROR", str(e)[:60]))
            worst = max(worst, 2)
            continue
        metric, value = _score(tape, rec, marks, texts)
        if any(isinstance(act, Clip) for act in tape.acts):
            since = marks.get("a0.speech_start", 0.0)
            replies = [txt for at, who, txt in texts if who == "assistant" and at >= since and txt.strip()]
            print(f"  · assistant replied: {replies}", file=sys.stderr)
        verdict = "ERROR" if st["error"] else _verdict(metric, value)
        if verdict == "n/a" and not replied(rec, marks):
            verdict = "NO-REPLY"
        elif verdict == "n/a" and any(k.endswith(".audible_until") for k in marks):
            verdict = "NO-OVERLAP"  # barge tape, but the agent was already silent — nothing was actually cut off
        if dump or verdict in {"NO-REPLY", "FAIL", "ERROR"}:
            print(timeline(rec, marks), file=sys.stderr)
        worst = max(worst, VERDICT_SEVERITY[verdict])
        if metric == "response_latency_series":
            n_rescued = rescued_turns(rec, marks)
            rescued += n_rescued
            turns_seen += len(tape.acts)
            series.extend(value or [])
            flag = f"  [{n_rescued} rescued by the control plane]" if n_rescued else ""
            print(f"  · {len(value or [])} model replies: {value}{flag}  (running n={len(series)})", file=sys.stderr)
        detail = st["error"] or (value if value is not None else "—")
        rows.append((tape.label, metric, verdict, detail))
        if st.get("caller_turns") is not None:
            for key in ("rungs", "eou_scores", "resumed_after_commit"):
                for bucket, count in (st.get(FLAT_TURN_KEYS[key]) or {}).items():
                    rung_totals[key][bucket] += count
            print(
                f"  · caller turns: {st.get('caller_turn_rungs')}  resumed: {st.get('caller_resumed_after_commit')}",
                file=sys.stderr,
            )
        if st.get("turn_latency") and st["turn_latency"].get("turn_count"):
            inference = st["turn_latency"]["inference"]
            inference_runs.append(inference)
            print(f"  · provider inference, speech stop to first audio: {inference}", file=sys.stderr)

    print("\n" + "=" * 78)
    print(f"{'tape':<18}{'metric':<28}{'verdict':<8}value")
    print("-" * 78)
    for label, metric, verdict, value in rows:
        print(f"{label:<18}{metric:<28}{verdict:<8}{value}")
    print("=" * 78)
    if any(rung_totals.values()):
        commits = sum(rung_totals["rungs"].values())
        shares = ", ".join(
            f"{bucket}: {count} ({count / commits:.0%})" for bucket, count in sorted(rung_totals["rungs"].items())
        )
        print(f"caller turns committed  n={commits}  {shares}")
        print(f"  eou scores by rung: {dict(sorted(rung_totals['eou_scores'].items()))}")
        print(f"  resumed after commit: {dict(sorted(rung_totals['resumed_after_commit'].items()))}")
    if inference_runs:
        print(f"provider inference per call, speech stop to first audio, ms: {inference_runs}")
    if series:
        series.sort()
        q = lambda pct: series[min(len(series) - 1, int(len(series) * pct))]
        print(
            f"caller-perceived reply latency  n={len(series)}  "
            f"p50={q(0.50)}ms  p90={q(0.90)}ms  p95={q(0.95)}ms  p99={q(0.99)}ms  max={series[-1]}ms"
        )
        silent = turns_seen - len(series) - rescued
        print(
            f"MODEL REPLIES ONLY — excluded {rescued} turn(s) the control plane rescued and "
            f"{silent} that produced nothing, out of {turns_seen}. A rescue counted as a reply is a "
            f"compensation laundering itself into the number that justifies it."
        )
        print("=" * 78)
    print("Thresholds are DIRECTIONAL calibration anchors, not a gate — read the raw numbers.")
    return 0 if worst == 0 else worst


def _selftest() -> int:
    loud, quiet = b"\x00\x40" * (FRAME_BYTES // 2), bytes(FRAME_BYTES)
    paused_turn = loud * 5 + quiet * 15 + loud * 5 + quiet * 3 + loud * 5 + quiet * 20
    assert internal_gaps(paused_turn) == [(5 * FRAME_MS / 1000, 20 * FRAME_MS / 1000)]
    assert internal_gaps(loud * 10) == []
    assert internal_gaps(quiet * 10) == []
    assert score_pause_audible([(0.3, "audio")], 0.2, 1.0) is True
    assert score_pause_audible([(1.5, "audio")], 0.2, 1.0) is False
    assert score_barge_overlap([(1.9, "user_on")], 0.4, 5.0) == 1500
    assert score_barge_overlap([], 0.4, 5.0) == 4600  # never told to stop → heard to the end of the buffer
    assert score_barge_overlap([(1.9, "user_on")], 0.4, 0.2) is None  # already quiet → nothing interrupted
    assert score_injected_barge([(t / 10, "^injected") for t in range(0, 26)], 0.4)[0] == 2100
    assert score_injected_barge([(0.5, "^injected"), (2.5, "^injected"), (1.2, "user_on")], 0.4)[0] == 100
    assert score_injected_barge([(0.1, "^injected")], 0.4) is None  # nothing playing → unmeasurable, not a pass
    assert score_injected_barge([(0.5, "^injected"), (2.5, "^injected"), (1.2, "queue_drop")], 0.4)[0] == 100
    assert score_barge_overlap([(1.9, "queue_drop")], 0.4, 5.0) == 1500
    quiet_then_loud = bytes(FRAME_BYTES * 3) + (b"\x00\x40" * (FRAME_BYTES // 2))
    assert abs(leading_silence_seconds(quiet_then_loud) - 3 * FRAME_MS / 1000) < 1e-9
    assert leading_silence_seconds(bytes(FRAME_BYTES * 4)) == 0.0  # all silence → no onset to find
    loud_then_quiet = (b"\x00\x40" * (FRAME_BYTES // 2)) + bytes(FRAME_BYTES * 2)
    assert abs(trailing_silence_seconds(loud_then_quiet) - 2 * FRAME_MS / 1000) < 1e-9
    assert trailing_silence_seconds(bytes(FRAME_BYTES * 4)) == 0.0
    assert score_response_latency([(3.0, "audio")], 2.0) == 1000  # 1s felt delay
    two_turns = {"a0.speech_end": 0.5, "a1.speech_end": 5.0}
    assert latency_series([(1.0, "audio"), (5.5, "audio")], two_turns) == [500, 500]
    assert latency_series([(5.5, "audio")], two_turns) == [500]  # a DEAD turn must not bank the next turn's audio
    assert latency_series([(6.0, "audio"), (1.2, "audio")], {"a0.speech_end": 1.0}) == [200]  # rec order-independent
    assert latency_series([], two_turns) == []
    inj = [(1.0, "audio"), (1.0, "^injected"), (5.5, "audio")]
    assert latency_series(inj, two_turns) == [500]  # the rescue clip is NOT an answer
    assert rescued_turns(inj, two_turns) == 1
    assert rescued_turns([(1.0, "audio"), (5.5, "audio")], two_turns) == 0
    assert score_response_latency([], 2.0) is None
    assert score_pause_audible([(1.5, "audio")], 1.0, 3.0) is True
    assert score_pause_audible([(5.0, "audio")], 1.0, 3.0) is False
    assert score_pause_audible([(0.5, "audio")], 1.0, 3.0) is None
    assert score_pause_audible([(1.5, "user_off"), (5.0, "audio")], 1.0, 3.0) is False
    assert score_kb_reply_latency([(1.0, "audio"), (1.2, "tool_call"), (4.0, "audio")], 1.2) == 2800
    assert score_kb_reply_latency([], 1.2) is None  # no reply at all is a different failure, not latency
    assert replied([(3.0, "audio")], {"a0.speech_end": 2.0}) is True
    assert replied([(1.0, "audio")], {"a0.speech_end": 2.0}) is False  # only the greeting; nothing after the caller
    assert replied([(3.0, "audio")], {"a0.barge_start": 2.0}) is True  # barge tapes anchor on the cut-in instead
    assert _verdict("response_latency_ms", 3500) == "FAIL"
    assert _verdict("pause_audible_interruption", True) == "FAIL"
    assert _verdict("pause_audible_interruption", None) == "NO-REPLY"
    assert _verdict("barge_in_overlap_ms", 600) == "PASS"
    assert _verdict("barge_in_overlap_ms", -200) == "NO-OVERLAP"
    assert _verdict("response_latency_ms", -200) == "EARLY"
    for m, v in [("response_latency_ms", 500), ("response_latency_ms", -1), ("response_latency_ms", None)]:
        assert _verdict(m, v) in VERDICT_SEVERITY
    assert {"NO-OVERLAP", "EARLY", "NO-REPLY", "ERROR"} <= VERDICT_SEVERITY.keys()
    print("selftest OK")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn-taking & latency stress tapes over the real web-call (manual).")
    parser.add_argument("--tape", action="append", choices=[tape.label for tape in TAPES], default=[])
    parser.add_argument("--assistant-id", default=None, help="reuse an existing KB-backed assistant, skip setup")
    parser.add_argument(
        "--selftest", action="store_true", help="verify the metric math on synthetic timelines (no network)"
    )
    parser.add_argument(
        "--dump",
        action="store_true",
        help="print the recorded timeline for every tape, not just failures",
    )
    parser.add_argument(
        "--echo",
        type=float,
        default=0.0,
        help="mirror the assistant's own audio back at this gain — what a leg with no echo cancellation does",
    )
    parser.add_argument("--repeat", type=int, default=1, help="run the selected tapes N times and pool the readings")
    parser.add_argument("--base-url", default=API_BASE_URL, help="backend arm to exercise (supports side-by-side A/B)")
    parser.add_argument(
        "--corpus-pause",
        type=Path,
        help="replay an exact smart_turn *-partial-*.npy prefix, pause, then its complete waveform remainder",
    )
    parser.add_argument("--corpus-gap", type=float, default=0.45, help="mid-utterance gap for --corpus-pause")
    parser.add_argument(
        "--speed",
        type=float,
        default=CALLER_SPEED,
        help="caller TTS tempo for synthesized tapes (0.75 slow, 1.25 fast)",
    )
    args = parser.parse_args()
    sys.exit(
        _selftest()
        if args.selftest
        else asyncio.run(
            _run(
                args.tape,
                args.assistant_id,
                args.dump,
                args.echo,
                args.repeat,
                args.base_url,
                args.corpus_pause,
                args.corpus_gap,
                args.speed,
            )
        )
    )


if __name__ == "__main__":
    main()
