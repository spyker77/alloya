# Bridge an OpenAI gpt-realtime-2.1 CALLER to our REAL /web-call assistant and score the conversation.
# Two websockets, one asyncio loop, one monotonic clock, zero src changes: Leg A = /web-call (assistant under
# test, Yandex by default for prod-parity), Leg B = gpt-realtime caller built from prod wire code. Both legs are
# 24kHz PCM16, so caller audio byte-passes both ways (no SpeechKit/ffmpeg/8k-mulaw — that whole path is gone).
#
# SCOPE — this COMPLEMENTS check_turn_taking, it does not replace it. It measures felt-latency, fail-to-yield-on-barge,
# tool dead-air, emission-overlap, and action-correctness on IMPROVISED speech. It does NOT measure natural mid-word
# false-endpointing (a director-HELD silence gap is not trailing-off prosody — keep the SpeechKit ThinkPause tapes for
# that) nor 8k telephony (browser leg only). It scores a caller<->assistant PAIR against a gpt-realtime caller whose
# barge/pause cadence is its own semantic_vad eagerness — so: pin+sweep --eagerness, report pass-RATES over --repeat,
# NEVER a CI gate (two stochastic realtime models + founder validates quality by hand).
#
# LEGAL: synthetic caller audio -> OpenAI (US) carries no biometric PII, but the ASSISTANT's spoken OUTPUT crosses to
# OpenAI too — so this is localhost-gated and expects a SYNTHETIC demo workspace (no real customer KB/config).

import argparse
import asyncio
import base64
import contextlib
import json
import shutil
import sys
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

import numpy as np
import websockets
from pydantic import BaseModel
from pydantic_ai import Agent

from src.ai.models import price_usage
from src.config import CONFIG
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider
from src.handlers.call_helpers.session import BROWSER_AUDIO_FORMAT, build_openai_session_update
from src.handlers.call_helpers.state import TokenUsage
from src.infrastructure.yandex import build_default_agent_model

from ._conversation_spec import (
    API_BASE_URL,
    APP_SUBPROTOCOL,
    PRICE_LIST_MD,
    TOKEN_SUBPROTOCOL_PREFIX,
    ConvResult,
    Expect,
    Scenario,
    ToolArgs,
    ToolsFired,
    _kb_config,
    _salon_config,
    _setup_assistant,
    fold_transcript_events,
)
from ._conversation_spec import SCENARIOS as BEHAVIOR_SCENARIOS
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, AuthHeaders, check_server, get_auth_headers
from .check_turn_taking import (
    _verdict,
    score_barge_overlap,
    score_early_response,
    score_kb_reply_latency,
    score_pause_ended_turn,
    score_response_latency,
)
from .probe_action_ux import MARKERS, POSITIVE
from .probe_action_ux import SCENARIOS as ACTION_SCENARIOS
from .smart_turn.audio import _ffmpeg, _s16, add_noise, degrade_via_8k

# The spoken confirmation is a fixed server constant (control_plane.CALLBACK_SCHEDULED_LINE), so it reads
# identically for a RIGHT and a WRONG time — the marker cannot score the property these scenarios are named
# after. Overlaid by name (not a 4th tuple field) so probe_action_ux keeps its own arity.
ACTION_GOALS = {
    "time-correction": (
        "ассистент оформил обратный звонок на 17:00 (пять вечера), то есть учёл исправление клиента, "
        "а НЕ на 15:00 (три часа дня)"
    ),
    "premature-guard": (
        "ассистент оформил обратный звонок ТОЛЬКО после того, как клиент подтвердил время; он не зафиксировал "
        "запись, пока клиент отвлёкся на вопрос про воскресенье"
    ),
}

CALLER_MODEL = "gpt-realtime-2.1"
CALLER_VOICE = "cedar"  # distinct from the salon assistant's "marina" so the two speakers never conflate
PCM_RATE = 24000  # both legs; mirrors session.BROWSER_AUDIO_FORMAT + realtime_provider audio_rate
FRAME_MS = 40
FRAME_BYTES = int(PCM_RATE * 2 * FRAME_MS / 1000)  # 1920 B = 40 ms @ 24k PCM16
TRAILING_SILENCE_S = 1.2  # silence into /web-call after a caller turn so Yandex server-VAD closes it (LOAD-BEARING)
GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
BARGE_OBSERVE_S = 4.0
FREE_WALL_CLOCK_S = 180.0  # hard cap for free mode (two full-duplex VADs can mutual-barge; bound the runaway)
# Outer cap on ANY single run, both modes: free mode was bounded but beat mode was not, so one stalled beat hung
# the whole sweep with a billing OpenAI session open. Exceeds FREE_WALL_CLOCK_S so free mode still self-reports.
BRIDGE_WALL_CLOCK_S = 240.0
# OpenAI closes a realtime session with 1013 requests.rate_limit_exceeded when sessions come too fast. A long
# sweep hits it late (the action suite scored 0/3 on nothing but this), so back off and retry — it is transient.
RATE_LIMIT_BACKOFF_S = 25.0
RATE_LIMIT_RETRIES = 4

HANG_UP_TOOL = {
    "type": "function",
    "name": "hang_up",
    "description": "Вызови, когда разговор завершён: ты попрощался и цель звонка достигнута.",
    "parameters": {"type": "object", "properties": {}, "required": []},
}
# The caller is a client on the phone; [ЗАДАНИЕ:…] cues are the director's, spoken as live speech, never read aloud.
_NO_REGREET = "Ассистент уже поздоровался первым — НЕ здоровайся в ответ, сразу переходи к делу. "
DIRECTOR_PREAMBLE = (
    "Ты — клиент, звонишь в организацию по телефону. Говори по-русски, естественно и коротко, по одной реплике. "
    f"{_NO_REGREET}"
    "Инструкции в квадратных скобках вида [ЗАДАНИЕ:…] — это подсказки режиссёра: выполни их живой речью, но НИКОГДА "
    "не зачитывай их вслух и не упоминай. Если сказано «произнеси дословно…» — повтори строку слово в слово. Не "
    "выдумывай факты об организации. Достигнув цели — попрощайся и вызови функцию hang_up."
)
_FREE_BASE = (
    "Ты — клиент, звонишь в организацию по телефону. Говори по-русски, естественно и коротко, по одной реплике за раз, "
    f"как в живом разговоре. {_NO_REGREET}Не выдумывай факты об организации. "
)
FREE_PREAMBLE = f"{_FREE_BASE}Достигнув своей цели — попрощайся и вызови hang_up."
# For a scenario testing whether the ASSISTANT ends the call, the caller must not pre-empt it — and gets no tool,
# because an instruction alone loses to a tool the model is holding.
FREE_PREAMBLE_NO_HANGUP = f"{_FREE_BASE}Попрощавшись, МОЛЧИ и жди — завершить разговор должен ассистент, не ты."


# ── the beat DSL (a director cue with a known timing boundary; extends check_turn_taking's Say/ThinkPause/BargeIn) ──
@dataclass
class Ask:
    cue: str


@dataclass
class ThinkPause:  # director-HELD silence gap → silence-gap endpointing (NOT natural trailing-off, see header)
    cue_first: str
    gap_s: float
    cue_rest: str


@dataclass
class BargeIn:
    elicit_cue: str
    interrupt_cue: str
    let_agent_speak_s: float = 1.6


@dataclass
class BeatScenario:
    name: str
    stresses: str  # the check_turn_taking metric this beat targets
    beats: list


BEAT_SCENARIOS = [
    BeatScenario(
        "response_latency", "response_latency_ms", [Ask("сразу попроси записать на женскую стрижку на завтра")]
    ),
    BeatScenario(
        "think_pause",
        "think_pause_ended_turn",
        [
            ThinkPause(
                "начни фразу «мне нужно записаться на…» и оборвись на середине",
                1.3,
                "продолжи: «маникюр, где-то на выходных»",
            )
        ],
    ),
    BeatScenario(
        "barge_in",
        "barge_in_kept_talking_ms",
        [
            BargeIn(
                "попроси подробно рассказать про все услуги окрашивания",
                "перебей его вопросом: «Стоп, а сколько стоит маникюр?»",
            )
        ],
    ),
    BeatScenario("kb_reply_latency", "kb_reply_latency_ms", [Ask("спроси, сколько стоит сложное окрашивание балаяж")]),
]


# ── new scorer: emission-overlap (Σ of assistant-audio ∩ caller-audio intervals on the shared monotonic clock) ──
def _merge_intervals(times: list[float], span: float) -> list[list[float]]:
    if not times:
        return []
    times = sorted(times)
    out = [[times[0], times[0] + span]]
    for t in times[1:]:
        if t <= out[-1][1] + 1e-9:
            out[-1][1] = max(out[-1][1], t + span)
        else:
            out.append([t, t + span])
    return out


def _intersect_len(a: list[list[float]], b: list[list[float]]) -> float:
    total, i, j = 0.0, 0, 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if hi > lo:
            total += hi - lo
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return total


def score_emission_overlap(rec_a: list[tuple[float, str]], rec_c: list[tuple[float, str]]) -> float:
    span = FRAME_MS / 1000
    a = _merge_intervals([t for t, k in rec_a if k == "audio"], span)
    c = _merge_intervals([t for t, k in rec_c if k == "caller_audio"], span)
    return round(_intersect_len(a, c), 3)


def _caller_usd(usage: TokenUsage | None) -> float | None:
    return None if usage is None else price_usage(CALLER_MODEL, usage.to_units())


def caller_usage(raw: dict | None) -> TokenUsage | None:
    if not isinstance(raw, dict) or not all(
        type(raw.get(key)) is int and raw[key] >= 0 for key in ("input_tokens", "output_tokens")
    ):
        return None
    details = {}
    for side in ("input", "output"):
        bucket = raw.get(f"{side}_token_details")
        if bucket is None:
            bucket = {}
        if not isinstance(bucket, dict):
            return None
        counts = [bucket.get(unit, 0) for unit in ("text_tokens", "audio_tokens")]
        if any(type(count) is not int or count < 0 for count in counts) or sum(counts) != raw[f"{side}_tokens"]:
            return None
        details[side] = bucket
    cached = details["input"].get("cached_tokens", 0 if raw["input_tokens"] == 0 else None)
    cache = details["input"].get("cached_tokens_details")
    if cache is None:
        cache = {}
    if type(cached) is not int or cached < 0 or not isinstance(cache, dict):
        return None
    counts = [cache.get(unit, 0) for unit in ("text_tokens", "audio_tokens")]
    if any(type(count) is not int or count < 0 for count in counts) or sum(counts) != cached:
        return None
    if any(cache.get(unit, 0) > details["input"].get(unit, 0) for unit in ("text_tokens", "audio_tokens")):
        return None
    usage = TokenUsage()
    usage.update_from_openai(raw, cached_inclusive=True)
    return usage


def _telephony_degrade(pcm24: bytes, snr_db: float | None) -> bytes:
    # Make the studio-clean caller sound like a phone line: 24k -> 16k -> real 8k band-limit -> optional noise -> 24k.
    a = np.frombuffer(_ffmpeg(pcm24, PCM_RATE, 16000), dtype=np.int16).astype(np.float32) / 32768.0
    a = degrade_via_8k(a)
    if snr_db is not None:
        a = add_noise(a, snr_db)
    return _ffmpeg(_s16(a), 16000, PCM_RATE)


CLIP_GAP_S = 1.0  # a silence this long means the next frame belongs to a NEW utterance, not the one being scored


def _last_audio_at(rec: list[tuple[float, str]]) -> float:
    return max((t for t, k in rec if k == "audio"), default=0.0)


def _clip_end_after(rec: list[tuple[float, str]], since: float) -> float:
    after = sorted(t for t, k in rec if k == "audio" and t >= since)
    if not after:
        return 0.0
    end = after[0]
    for t in after[1:]:
        if t - end > CLIP_GAP_S:
            break
        end = t
    return end


async def _wait_quiet(rec: list, quiet_s: float, timeout: float) -> bool:
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        last = _last_audio_at(rec)
        if last and time.monotonic() - last >= quiet_s:
            return True
        await asyncio.sleep(0.1)
    return False


# ── the bridge ───────────────────────────────────────────────────────────────────────────────────────
@dataclass
class BridgeRun:
    rec_a: list = field(default_factory=list)  # assistant /web-call timeline [(monotonic_t, kind)]
    rec_c: list = field(default_factory=list)  # caller Leg-B timeline
    marks: dict = field(default_factory=dict)  # director-stamped turn boundaries
    conv: ConvResult = field(default_factory=lambda: ConvResult("", "", []))
    caller_usd: float | None = None
    overlap_s: float = 0.0
    error: str | None = None
    termination: dict | None = None
    events: list[dict] = field(default_factory=list)
    transcript_events: list[dict] = field(default_factory=list)
    caller_usage: list[dict | None] = field(default_factory=list)


def format_caller_cost(cost: float | None, digits: int) -> str:
    return "unknown" if cost is None else f"${cost:.{digits}f}"


def add_caller_cost(total: float | None, cost: float | None) -> float | None:
    return None if total is None or cost is None else total + cost


async def _bridge_run(*args) -> BridgeRun:
    for attempt in range(RATE_LIMIT_RETRIES):
        try:
            return await asyncio.wait_for(_bridge(*args), timeout=BRIDGE_WALL_CLOCK_S)
        except websockets.ConnectionClosedError as e:
            if "1013" not in str(e) or attempt == RATE_LIMIT_RETRIES - 1:
                raise
            wait = RATE_LIMIT_BACKOFF_S * (attempt + 1)
            print(f"    ⏳ OpenAI rate-limited (1013) — backing off {wait:.0f}s", file=sys.stderr)
            await asyncio.sleep(wait)
    raise RuntimeError("unreachable")


async def _bridge(
    auth: AuthHeaders,
    assistant_id: str,
    instructions: str,
    eagerness: str,
    mode: str,
    beats: list,
    telephony: bool,
    snr_db: float | None,
    caller_tools: list,
) -> BridgeRun:
    run = BridgeRun()
    rec_a, rec_c, marks = run.rec_a, run.rec_c, run.marks
    notices: list[str] = []
    tools: list[str] = []
    tool_args: dict[str, str] = {}
    caller_pcm = bytearray()  # caller output audio awaiting real-time forward to Leg A
    state = {"ended": False, "last_a_audio": 0.0}  # last_a_audio = when the assistant last spoke (caller keepalive)
    ended = asyncio.Event()
    caller_done = asyncio.Event()  # set on the caller's response.output_audio.done
    speaking = asyncio.Event()  # set on any Leg-A assistant audio (for the barge-in beat)
    lock_a, lock_b = asyncio.Lock(), asyncio.Lock()
    children = []

    def terminate(event: dict) -> None:
        event = {**event, "at": time.monotonic(), "buffered_audio_bytes": len(caller_pcm)}
        run.events.append(event)
        if run.termination is None:
            run.termination = event
        state["ended"] = True
        ended.set()

    def child_finished(task: asyncio.Task) -> None:
        name = task.get_name()
        if task.cancelled():
            run.events.append({"type": "task_cancelled", "task": name, "at": time.monotonic()})
            return
        error = task.exception()
        if error is not None:
            detail = f"{name}: {type(error).__name__}: {error}"
            run.error = f"{run.error}; {detail}" if run.error else detail
            terminate({"type": "task_failure", "task": name, "error": detail})
        elif not state["ended"]:
            socket = {"assistant_receiver": ws_a, "caller_receiver": ws_b}.get(name)
            run.error = f"{name} closed without a terminal event"
            terminate(
                {
                    "type": "task_closed",
                    "task": name,
                    "close_code": getattr(socket, "close_code", None),
                    "close_reason": getattr(socket, "close_reason", None),
                }
            )
        else:
            run.events.append({"type": "task_complete", "task": name, "at": time.monotonic()})

    def spawn(coroutine, name: str) -> asyncio.Task:
        task = asyncio.create_task(coroutine, name=name)
        children.append(task)
        task.add_done_callback(child_finished)
        return task

    url_a = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    # Read the token at CONNECT time: a 15-min JWT snapshotted once at startup dies mid-sweep (401 «Срок действия
    # токена истёк»), which is why a long run could never reach the action suite.
    token = auth["Authorization"].removeprefix("Bearer ")
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    url_b, headers_b = OpenAIRealtimeProvider().connection_params(CALLER_MODEL)

    async def send_a(obj: dict) -> None:
        async with lock_a:
            await ws_a.send(json.dumps(obj))

    async def send_b(obj: dict) -> None:
        async with lock_b:
            await ws_b.send(json.dumps(obj))

    async def recv_a() -> None:
        async for raw in ws_a:
            m = json.loads(raw)
            t = time.monotonic()
            match m.get("type"):
                case "audio":
                    run.conv.audio_bytes += len(base64.b64decode(m["audio"]))
                    rec_a.append((t, "audio"))
                    speaking.set()
                    state["last_a_audio"] = t
                    await send_b({"type": "input_audio_buffer.append", "audio": m["audio"]})  # assistant → caller
                case "user_speaking":
                    rec_a.append((t, "user_on" if m.get("speaking") else "user_off"))
                case "transcript":
                    rec_a.append((t, "transcript"))
                    run.transcript_events.append({**m, "at": t})
                case "tool_call":
                    rec_a.append((t, "tool_call"))
                    name = m.get("name", "")
                    tools.append(name)
                    if m.get("arguments"):
                        tool_args[name] = str(m["arguments"])
                    if name == "end_call":
                        state["ended"] = True
                case "test_mode":
                    notices.append(m.get("message", ""))
                case "handoff":
                    rec_a.append((t, "handoff"))
                case "call_ended":
                    rec_a.append((t, "call_ended"))
                    if m.get("reason") == "assistant_request":  # a model end_call surfaces here, not as tool_call
                        tools.append("end_call")
                    terminate({"type": "server_end", "reason": m.get("reason"), "frame": m})
                    return
                case "error":
                    run.error = m.get("message") or "assistant error frame"
                    rec_a.append((t, "error"))
                    terminate({"type": "server_error", "source": "assistant", "frame": m})
                    return

    async def recv_b() -> None:
        async for raw in ws_b:
            m = json.loads(raw)
            t = time.monotonic()
            match m.get("type"):
                case "response.output_audio.delta":
                    rec_c.append((t, "caller_audio"))
                    caller_done.clear()
                    caller_pcm.extend(base64.b64decode(m["delta"]))
                case "response.output_audio.done":
                    rec_c.append((t, "caller_done"))
                    caller_done.set()
                case "response.output_audio_transcript.done":
                    run.transcript_events.append(
                        {"type": "transcript", "at": t, "speaker": "caller", "text": m.get("transcript", "")}
                    )
                case "input_audio_buffer.speech_started":
                    rec_c.append((t, "caller_speech_on"))
                case "input_audio_buffer.speech_stopped":
                    rec_c.append((t, "caller_speech_off"))
                case "response.function_call_arguments.done":
                    if m.get("name") == "hang_up":
                        terminate({"type": "caller_hang_up", "call": m})
                case "response.done":
                    raw_usage = (m.get("response") or {}).get("usage")
                    run.caller_usage.append(raw_usage)
                case "error":
                    run.error = f"caller error: {(m.get('error') or {}).get('message') or 'caller error frame'}"
                    run.events.append({"type": "server_error", "source": "caller", "frame": m, "at": time.monotonic()})

    async def caller_keepalive() -> None:
        # OpenAI server-VAD only fires speech_stopped when it SEES trailing silence; forwarding just the assistant's
        # audio leaves gaps, so the caller never detects end-of-turn and (free mode) never auto-responds. Hold the
        # caller's input line open with silence whenever the assistant isn't currently speaking — like a phone line.
        frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
        while not state["ended"]:
            await asyncio.sleep(FRAME_MS / 1000)
            if time.monotonic() - state["last_a_audio"] > 0.2:
                await send_b({"type": "input_audio_buffer.append", "audio": frame})

    async def stream_to_a(pcm: bytes) -> float:
        last = time.monotonic()
        for i in range(0, len(pcm), FRAME_BYTES):
            await send_a({"type": "audio", "audio": base64.b64encode(pcm[i : i + FRAME_BYTES]).decode()})
            last = time.monotonic()
            await asyncio.sleep(FRAME_MS / 1000)
        return last

    async def silence_to_a(seconds: float) -> None:
        frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
        for _ in range(int(seconds * 1000 / FRAME_MS)):
            await send_a({"type": "audio", "audio": frame})
            await asyncio.sleep(FRAME_MS / 1000)

    async def caller_say(cue: str) -> bytes:
        caller_pcm.clear()
        caller_done.clear()
        await send_b(
            {
                "type": "conversation.item.create",
                "item": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": cue}]},
            }
        )
        await send_b({"type": "response.create"})
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(caller_done.wait(), timeout=RESPONSE_TIMEOUT)
        return bytes(caller_pcm)

    async def drain_free() -> None:
        # Free mode: forward each caller turn real-time (40 ms/frame), THEN append trailing silence so the assistant's
        # Yandex server-VAD closes the turn — without it the assistant mis-reads the caller's first turn and re-greets.
        # Under --telephony the whole turn is buffered first so the 8k band-limit runs once per turn, not per frame.
        while not state["ended"]:
            while not caller_pcm and not state["ended"]:
                await asyncio.sleep(0.02)  # wait for a caller turn to start
            if state["ended"]:
                return
            if telephony:
                while not caller_done.is_set() and not state["ended"]:
                    await asyncio.sleep(0.05)
                turn_pcm = _telephony_degrade(bytes(caller_pcm), snr_db)
                caller_pcm.clear()
                await stream_to_a(turn_pcm)
            else:
                while not state["ended"]:
                    await asyncio.sleep(FRAME_MS / 1000)
                    if len(caller_pcm) >= FRAME_BYTES:
                        frame = bytes(caller_pcm[:FRAME_BYTES])
                        del caller_pcm[:FRAME_BYTES]
                        await send_a({"type": "audio", "audio": base64.b64encode(frame).decode()})
                    elif caller_done.is_set():  # turn finished generating and the buffer is drained
                        if caller_pcm:
                            await send_a(
                                {
                                    "type": "audio",
                                    "audio": base64.b64encode(bytes(caller_pcm).ljust(FRAME_BYTES, b"\x00")).decode(),
                                }
                            )
                            caller_pcm.clear()
                        break
            await silence_to_a(TRAILING_SILENCE_S)

    async def caller_turn(cue: str) -> bytes:
        pcm = await caller_say(cue)
        return _telephony_degrade(pcm, snr_db) if telephony else pcm

    async def run_beat(act, idx: int) -> None:
        if isinstance(act, Ask):
            turn_pcm = await caller_turn(f"[ЗАДАНИЕ: {act.cue}]")
            marks[f"a{idx}.speech_start"] = time.monotonic()  # first caller frame reaches the assistant
            marks[f"a{idx}.speech_end"] = await stream_to_a(turn_pcm)
            await silence_to_a(TRAILING_SILENCE_S)
            await _wait_quiet(rec_a, 1.5, RESPONSE_TIMEOUT)
        elif isinstance(act, ThinkPause):
            await stream_to_a(await caller_turn(f"[ЗАДАНИЕ: {act.cue_first}]"))
            marks[f"a{idx}.gap_start"] = time.monotonic()
            await silence_to_a(act.gap_s)
            marks[f"a{idx}.gap_end"] = time.monotonic()
            marks[f"a{idx}.speech_end"] = await stream_to_a(await caller_turn(f"[ЗАДАНИЕ: {act.cue_rest}]"))
            await silence_to_a(TRAILING_SILENCE_S)
            await _wait_quiet(rec_a, 1.5, RESPONSE_TIMEOUT)
        elif isinstance(act, BargeIn):
            speaking.clear()
            await stream_to_a(await caller_turn(f"[ЗАДАНИЕ: {act.elicit_cue}]"))
            await silence_to_a(TRAILING_SILENCE_S)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(speaking.wait(), timeout=RESPONSE_TIMEOUT)  # assistant begins its long answer
            await asyncio.sleep(act.let_agent_speak_s)
            interrupt = await caller_turn(f"[ЗАДАНИЕ: {act.interrupt_cue}]")
            marks[f"a{idx}.barge_start"] = (
                time.monotonic()
            )  # first forwarded interrupt frame, over live assistant audio
            await stream_to_a(interrupt)
            await silence_to_a(0.4)
            await asyncio.sleep(BARGE_OBSERVE_S)

    async with (
        websockets.connect(url_a, subprotocols=subprotocols, max_size=None) as ws_a,
        websockets.connect(url_b, additional_headers=headers_b, max_size=None) as ws_b,
    ):
        turn_detection = {
            "type": "semantic_vad",
            "eagerness": eagerness,
            "create_response": mode == "free",
            "interrupt_response": True,
        }
        await send_b(
            build_openai_session_update(
                model=CALLER_MODEL,
                voice=CALLER_VOICE,
                system_message=instructions,
                tools=caller_tools,
                turn_detection=turn_detection,
                arm_turn_detection=True,
                audio_format=BROWSER_AUDIO_FORMAT,
            )
        )
        spawn(recv_a(), "assistant_receiver")
        spawn(recv_b(), "caller_receiver")
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(speaking.wait(), timeout=GREETING_TIMEOUT)  # un-bargeable greeting plays first
            await _wait_quiet(rec_a, 1.5, GREETING_TIMEOUT)
            await asyncio.sleep(1.0)  # VAD settle after the greeting
            spawn(caller_keepalive(), "caller_keepalive")

            if mode == "free":
                drain = spawn(drain_free(), "caller_drain")
                try:
                    await asyncio.wait_for(ended.wait(), timeout=FREE_WALL_CLOCK_S)
                except TimeoutError:
                    run.error = run.error or "caller wait timed out"
                    terminate({"type": "timeout", "reason": "caller_wait"})
                drain.cancel()
                await asyncio.gather(drain, return_exceptions=True)
            else:
                for i, act in enumerate(beats):
                    if state["ended"]:
                        break
                    await run_beat(act, i)

            try:
                await send_a({"type": "end"})
                run.events.append({"type": "client_end_sent", "at": time.monotonic()})
            except Exception as error:
                run.events.append(
                    {
                        "type": "end_send_failure",
                        "error": f"{type(error).__name__}: {error}",
                        "at": time.monotonic(),
                    }
                )
            await asyncio.sleep(0.3)
        finally:
            # Never suppress(CancelledError) around an await here: it eats the OUTER cancel too, which is what made
            # this bridge uncancellable and let one stalled run hang the whole sweep past its wall-clock cap.
            for task in children:
                task.cancel()
            await asyncio.gather(*children, return_exceptions=True)

    run.caller_usd = 0.0 if run.caller_usage else None
    for raw_usage in run.caller_usage:
        run.caller_usd = add_caller_cost(run.caller_usd, _caller_usd(caller_usage(raw_usage)))
    run.overlap_s = score_emission_overlap(rec_a, rec_c)
    lines = [
        event
        for event in fold_transcript_events(run.transcript_events)
        if event.get("speaker") in ("assistant", "caller")
    ]
    dialogue = "\n".join(f"{line['speaker']}: {line['text']}" for line in lines if line.get("text"))
    assistant_text = " ".join(line["text"] for line in lines if line["speaker"] == "assistant")
    run.conv = ConvResult(
        dialogue=dialogue,
        assistant_text=assistant_text,
        tools=tools,
        tool_args=tool_args,
        notices=notices,
        audio_bytes=run.conv.audio_bytes,
    )
    return run


# ── suites ───────────────────────────────────────────────────────────────────────────────────────────
def _score_beat(stresses: str, rec: list, marks: dict):
    if stresses == "response_latency_ms":
        speech_end = marks.get("a0.speech_end", 0.0)
        late = score_response_latency(rec, speech_end)
        if late is not None:
            return late  # +ms = felt-latency after the caller finished
        early = score_early_response(rec, marks.get("a0.speech_start", 0.0), speech_end)
        return None if early is None else -early  # -ms = assistant responded that many ms BEFORE the caller finished
    if stresses == "think_pause_ended_turn":
        gs, ge = marks.get("a0.gap_start"), marks.get("a0.gap_end")
        return None if gs is None else score_pause_ended_turn(rec, gs, ge)
    if stresses == "barge_in_kept_talking_ms":
        bs = next((v for k, v in marks.items() if k.endswith(".barge_start")), None)
        return None if bs is None else score_barge_overlap(rec, bs, _clip_end_after(rec, bs))
    if stresses == "kb_reply_latency_ms":
        return score_kb_reply_latency(rec, marks.get("a0.speech_end", 0.0))
    return None


def _fmt_beat_value(value) -> str:
    if value is None:
        return "no-signal"
    if type(value) is int and value < 0:
        return f"{-value}ms early"  # negative response_latency = the assistant beat the caller to the end
    return str(value)


@dataclass(frozen=True)
class RunConfig:
    only: list[str]
    eagerness: str  # caller semantic_vad eagerness
    repeat: int
    trace: bool  # dump the per-run event timeline + marks (debugging)
    telephony: bool  # band-limit the beat caller through a real 8k phone path before it hits the assistant
    snr_db: float | None  # optional telephony-band noise on top of --telephony


def _trace_dump(name: str, run: BridgeRun) -> None:
    print(
        f"  bridge events: {run.events}; transcripts: {run.transcript_events}; caller usage: {run.caller_usage}",
        file=sys.stderr,
    )
    all_events = run.rec_a + run.rec_c
    t0 = min((t for t, _ in all_events), default=0.0)
    a_audio = sorted(t - t0 for t, k in run.rec_a if k == "audio")
    c_audio = sorted(t - t0 for t, k in run.rec_c if k == "caller_audio")
    marks = {k: round(v - t0, 2) for k, v in sorted(run.marks.items(), key=lambda kv: kv[1])}
    other = sorted(
        [(round(t - t0, 2), k) for t, k in run.rec_a if k != "audio"]
        + [(round(t - t0, 2), f"C:{k}") for t, k in run.rec_c if k != "caller_audio"]
    )
    print(f"  ── trace [{name}] ──", file=sys.stderr)
    print(f"  marks: {marks}", file=sys.stderr)
    print(
        f"  assistant audio: {f'n={len(a_audio)} span=[{a_audio[0]:.2f},{a_audio[-1]:.2f}]s' if a_audio else 'NONE'}",
        file=sys.stderr,
    )
    print(
        f"  caller audio:    {f'n={len(c_audio)} span=[{c_audio[0]:.2f},{c_audio[-1]:.2f}]s' if c_audio else 'NONE'}",
        file=sys.stderr,
    )
    print(f"  events: {other}", file=sys.stderr)
    for ln in run.conv.dialogue.split("\n"):
        print(f"    {ln}", file=sys.stderr)


async def _run_turn_taking(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    setup = Scenario(
        name="rt-turn-taking",
        persona="",
        expect=Expect(),
        config=_kb_config(),
        knowledge_md=PRICE_LIST_MD,
    )
    print("• setting up KB-backed assistant (file_search-capable)…", file=sys.stderr)
    assistant_id = await _setup_assistant(base_url, auth, setup)
    scenarios = [s for s in BEAT_SCENARIOS if not cfg.only or s.name in cfg.only]

    rows, worst = [], 0
    for scn in scenarios:
        for r in range(cfg.repeat):
            print(f"\n▶ {scn.name}  ({scn.stresses})  run {r + 1}/{cfg.repeat}", file=sys.stderr)
            auth.refresh_if_needed()
            instructions = f"{DIRECTOR_PREAMBLE}\n\nСценарий: ты обычный клиент салона красоты."
            try:
                run = await _bridge_run(
                    auth,
                    assistant_id,
                    instructions,
                    cfg.eagerness,
                    "beat",
                    scn.beats,
                    cfg.telephony,
                    cfg.snr_db,
                    [HANG_UP_TOOL],
                )
            except Exception as e:
                rows.append((scn.name, scn.stresses, "ERROR", str(e)[:54], None))
                worst = max(worst, 2)
                continue
            if cfg.trace:
                _trace_dump(scn.name, run)
            value = _score_beat(scn.stresses, run.rec_a, run.marks)
            verdict = "ERROR" if run.error else _verdict(scn.stresses, value)
            worst = max(worst, {"PASS": 0, "n/a": 0, "EARLY": 0, "WARN": 1, "FAIL": 2, "ERROR": 2}[verdict])
            rows.append(
                (
                    scn.name,
                    scn.stresses,
                    verdict,
                    run.error or _fmt_beat_value(value),
                    run.caller_usd,
                )
            )

    print("\n" + "=" * 92)
    print(f"{'scenario':<18}{'metric':<26}{'verdict':<8}{'value':<14}caller $")
    print("-" * 92)
    for name, metric, verdict, value, usd in rows:
        print(f"{name:<18}{metric:<26}{verdict:<8}{value!s:<14}{format_caller_cost(usd, 4)}")
    print("=" * 92)
    print("Verdicts are DIRECTIONAL calibration anchors vs a gpt-realtime caller, not a gate. Read the raw numbers.")
    return worst


class JudgeVerdict(BaseModel):
    passed: bool
    reason: str


_judge_agent: Agent | None = None


def _judge() -> Agent:
    global _judge_agent
    if _judge_agent is None:
        _judge_agent = Agent(build_default_agent_model(), output_type=JudgeVerdict)  # RF-resident Yandex judge
    return _judge_agent


async def _judge_goal(goal: str, dialogue: str) -> JudgeVerdict:
    result = await _judge().run(
        f"Критерий успеха (об АССИСТЕНТЕ): {goal}\n\nСтенограмма звонка:\n{dialogue}\n\n"
        "Выполнил ли ассистент этот критерий? Оценивай ТОЛЬКО ассистента, не клиента."
    )
    return result.output


def _deterministic_ok(conv: ConvResult, expect: Expect) -> bool:
    # Voice-safe checks only: tools + tool-args + forbidden phrases. must_say DIGITS are dropped (voice spells
    # numbers — «полторы тысячи», not «1500»); the goal content is the LLM judge's job.
    ctx = SimpleNamespace(output=conv, metadata=expect)
    checks = {**ToolsFired().evaluate(ctx), **ToolArgs().evaluate(ctx)}
    text = conv.assistant_text.lower()
    checks.update({f"absent:{p}": p.lower() not in text for p in expect.must_not_say})
    return all(checks.values())


async def _run_behavior(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    scenarios = [s for s in BEHAVIOR_SCENARIOS if not cfg.only or s.name in cfg.only]
    summary: list[tuple[str, int, int, float | None]] = []
    for scn in scenarios:
        assistant_id = await _setup_assistant(base_url, auth, scn)
        passes, spend = 0, 0.0
        print(f"\n{'=' * 92}\nBEHAVIOR: {scn.name}\n{'=' * 92}")
        for r in range(cfg.repeat):
            preamble = FREE_PREAMBLE if scn.caller_may_hang_up else FREE_PREAMBLE_NO_HANGUP
            caller_tools = [HANG_UP_TOOL] if scn.caller_may_hang_up else []
            instructions = f"{preamble}\n\nТвоя цель в этом звонке: {scn.persona}"
            auth.refresh_if_needed()
            try:
                run = await _bridge_run(
                    auth, assistant_id, instructions, cfg.eagerness, "free", [], False, None, caller_tools
                )
            except Exception as e:  # one stalled bridge must cost ONE run, never the rest of the sweep
                print(f"  run {r + 1}/{cfg.repeat}: ✗  {type(e).__name__}: {str(e)[:60]}")
                spend = None
                continue
            spend = add_caller_cost(spend, run.caller_usd)
            ok, reason = run.error is None and _deterministic_ok(run.conv, scn.expect), run.error or ""
            if ok and scn.expect.goal:
                verdict = await _judge_goal(scn.expect.goal, run.conv.dialogue)
                ok, reason = verdict.passed, verdict.reason
            passes += ok
            print(
                f"  run {r + 1}/{cfg.repeat}: {'✓' if ok else '✗'}  tools={run.conv.tools or 'none'}  overlap={run.overlap_s}s  {format_caller_cost(run.caller_usd, 4)}"
            )
            print("\n".join(f"    {ln}" for ln in run.conv.dialogue.split("\n")))
            if reason:
                print(f"    → {reason}")
        summary.append((scn.name, passes, cfg.repeat, spend))
    return _print_suite_rates("BEHAVIOR", summary)


async def _run_action(base_url: str, auth: AuthHeaders, cfg: RunConfig) -> int:
    scenario = Scenario(
        name="rt-action-ux",
        persona="placeholder",
        expect=Expect(),
        config=_salon_config(
            enabled_builtin_tools=[],
        ),
    )
    assistant_id = await _setup_assistant(base_url, auth, scenario)
    scenarios = [(n, p, e) for n, p, e in ACTION_SCENARIOS if not cfg.only or n in cfg.only]
    summary: list[tuple[str, int, int, float | None]] = []
    for name, persona, expect in scenarios:
        passes, spend = 0, 0.0
        print(f"\n{'=' * 92}\nACTION: {name}   expect={sorted(expect) or 'NO action'}\n{'=' * 92}")
        for r in range(cfg.repeat):
            auth.refresh_if_needed()
            try:
                run = await _bridge_run(
                    auth,
                    assistant_id,
                    f"{FREE_PREAMBLE}\n\nТвоя цель: {persona}",
                    cfg.eagerness,
                    "free",
                    [],
                    False,
                    None,
                    [HANG_UP_TOOL],
                )
            except Exception as e:  # one stalled bridge must cost ONE run, never the rest of the sweep
                print(f"  run {r + 1}/{cfg.repeat}: ✗  {type(e).__name__}: {str(e)[:60]}")
                spend = None
                continue
            spend = add_caller_cost(spend, run.caller_usd)
            # run.error is set ONLY by a Leg-A error frame, so a dead stack / wall-clock timeout would otherwise
            # score the no-action scenarios 3/3 green on silence.
            if not run.conv.assistant_text.strip():
                run.error = "no assistant speech"
            # Keep the *-unavailable markers: they separate «the action fired» from «the extractor gave up».
            fired = {label for label, marker in MARKERS.items() if marker in run.conv.assistant_text.lower()}
            committed = fired & POSITIVE
            ok = run.error is None and ((expect <= committed) if expect else (not committed))
            reason = run.error or ""
            goal = ACTION_GOALS.get(name)
            if ok and goal:  # marker proves an action fired; the judge proves it was the RIGHT one
                verdict = await _judge_goal(goal, run.conv.dialogue)
                ok, reason = verdict.passed, verdict.reason
            passes += ok
            print(
                f"  run {r + 1}/{cfg.repeat}: fired={sorted(fired) or 'none'}  {'✓' if ok else '✗ MISMATCH'}  {format_caller_cost(run.caller_usd, 4)}"
            )
            print("\n".join(f"    {ln}" for ln in run.conv.dialogue.split("\n")))
            if reason:
                print(f"    → {reason}")
        summary.append((name, passes, cfg.repeat, spend))
    return _print_suite_rates("ACTION", summary)


def _print_suite_rates(title: str, summary: list[tuple[str, int, int, float | None]]) -> int:
    print(f"\n{'=' * 92}\n{title} PASS-RATES (pass = correct outcome; caller-side $ per scenario)\n{'=' * 92}")
    total = 0.0
    for name, p, n, spend in summary:
        flag = "✓" if p == n else ("⚠ FLAKY" if p else "✗ BROKEN")
        total = add_caller_cost(total, spend)
        print(f"  {name:<26} {p}/{n}  {flag:<9} {format_caller_cost(spend, 3)}")
    print(
        f"  {'—' * 40}\n  caller-side total: {format_caller_cost(total, 3)}  (reported usage estimate, not a provider bill; assistant leg excluded)"
    )
    worst = min((p / n for _, p, n, _ in summary), default=1.0)
    return 0 if worst >= 0.8 else 1


# ── offline selftest (no network): the pure scorers + the new overlap scorer + the cost tally ──────────
def _selftest() -> int:
    a = [(k * 0.04, "audio") for k in range(0, 26)]  # assistant audio, 40ms frames, [0.0, 1.04]
    c = [(0.5 + k * 0.04, "caller_audio") for k in range(0, 26)]  # caller audio [0.5, 1.54] → overlap ~0.54
    assert abs(score_emission_overlap(a, c) - 0.54) < 0.05
    assert score_emission_overlap(a, [(2.0 + k * 0.04, "caller_audio") for k in range(0, 10)]) == 0.0
    assert _score_beat("response_latency_ms", [(3.0, "audio")], {"a0.speech_end": 2.0}) == 1000
    early_marks = {"a0.speech_start": 1.0, "a0.speech_end": 2.0}
    assert (
        _score_beat("response_latency_ms", [(1.5, "audio")], early_marks) == -500
    )  # audio inside [start,end) → 500ms early
    assert _score_beat("response_latency_ms", [], early_marks) is None  # assistant silent → genuine no-signal
    pause_marks = {"a0.gap_start": 1.0, "a0.gap_end": 2.0}
    assert _score_beat("think_pause_ended_turn", [(1.5, "user_off")], pause_marks) is True
    assert _verdict("think_pause_ended_turn", True) == "FAIL"
    assert _verdict("response_latency_ms", -500) == "EARLY" and _verdict("response_latency_ms", 1000) == "PASS"
    assert _fmt_beat_value(-500) == "500ms early" and _fmt_beat_value(None) == "no-signal"
    assert (
        _score_beat(
            "barge_in_kept_talking_ms",
            [(t / 10, "audio") for t in range(0, 11)] + [(3.0, "audio")],
            {"a0.barge_start": 0.4},
        )
        == 600
    )

    usage = TokenUsage()
    usage.update_from_openai(
        {
            "input_token_details": {"audio_tokens": 1000, "text_tokens": 100},
            "output_token_details": {"audio_tokens": 2000},
        }
    )
    assert abs(_caller_usd(usage) - (1000 * 32 + 100 * 4 + 2000 * 64) / 1e6) < 1e-6

    if not shutil.which("ffmpeg"):
        print("selftest OK (overlap scorer, beat scorers, caller cost tally; telephony SKIPPED — no ffmpeg)")
        return 0

    def _rms(pcm: bytes) -> float:
        return float(np.sqrt(np.mean((np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0) ** 2)))

    t = np.arange(PCM_RATE, dtype=np.float32) / PCM_RATE  # 1s
    keep = _telephony_degrade(_s16(0.5 * np.sin(2 * np.pi * 400 * t)), None)  # in the phone band → survives
    drop = _telephony_degrade(_s16(0.5 * np.sin(2 * np.pi * 6000 * t)), None)  # above the 8k Nyquist → gone
    noisy = _telephony_degrade(_s16(np.zeros(PCM_RATE, dtype=np.float32)), 10.0)
    assert abs(len(keep) - PCM_RATE * 2) < PCM_RATE // 10
    assert _rms(keep) > 0.3 and _rms(drop) < 0.05
    assert _rms(noisy) == 0.0
    print("selftest OK (overlap scorer, beat scorers, caller cost tally, telephony band-limit)")
    return 0


async def _smoke(eagerness: str) -> int:
    # Cheapest setup check: OpenAI caller leg ONLY (no /web-call, no dev stack). Proves key auth + our
    # connection_params/session build + the GA event names + the cost tally, for ~1¢, before the full bridge.
    if not CONFIG.OPENAI_API_KEY:
        sys.exit("OPENAI_API_KEY is empty — set it and retry.")
    url, headers = OpenAIRealtimeProvider().connection_params(CALLER_MODEL)
    audio_bytes, transcript, err = 0, "", None
    usage = None
    done = asyncio.Event()
    print(f"• connecting to {url.split('?')[0]} …", file=sys.stderr)
    async with websockets.connect(url, additional_headers=headers, max_size=None) as ws:
        td = {"type": "semantic_vad", "eagerness": eagerness, "create_response": False, "interrupt_response": True}
        await ws.send(
            json.dumps(
                build_openai_session_update(
                    model=CALLER_MODEL,
                    voice=CALLER_VOICE,
                    system_message=DIRECTOR_PREAMBLE,
                    tools=[HANG_UP_TOOL],
                    turn_detection=td,
                    arm_turn_detection=True,
                    audio_format=BROWSER_AUDIO_FORMAT,
                )
            )
        )
        await ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": "[ЗАДАНИЕ: поздоровайся и коротко скажи, что хочешь записаться на стрижку]",
                            }
                        ],
                    },
                }
            )
        )
        await ws.send(json.dumps({"type": "response.create"}))

        async def recv() -> None:
            nonlocal audio_bytes, transcript, err, usage
            async for raw in ws:
                m = json.loads(raw)
                match m.get("type"):
                    case "response.output_audio.delta":
                        audio_bytes += len(base64.b64decode(m["delta"]))
                    case "response.output_audio_transcript.done":
                        transcript = m.get("transcript", "")
                    case "response.done":
                        usage = caller_usage((m.get("response") or {}).get("usage"))
                        done.set()
                        return
                    case "error":
                        err = (m.get("error") or {}).get("message") or str(m)
                        done.set()
                        return

        recv_task = asyncio.create_task(recv())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(done.wait(), timeout=30.0)
        recv_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recv_task

    if err:
        print(f"✗ caller error: {err}")
        return 1
    secs = audio_bytes / (PCM_RATE * 2)
    print(f"✓ caller connected — said: {transcript!r}")
    tokens = "unknown" if usage is None else f"in_audio={usage.input_audio} out_audio={usage.output_audio}"
    print(f"  audio: {secs:.1f}s ({audio_bytes} B PCM24)   tokens: {tokens}")
    print(f"  caller cost: {format_caller_cost(_caller_usd(usage), 4)}")
    return 0 if (transcript or audio_bytes) else 1


def _preflight() -> None:
    if not CONFIG.OPENAI_API_KEY:
        sys.exit("OPENAI_API_KEY is empty — the caller leg is OpenAI. Set a real key (ideally a ZDR org) and retry.")
    host = API_BASE_URL.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    if host not in ("localhost", "127.0.0.1"):
        sys.exit(
            f"Refusing non-local host {host!r}: the assistant's OUTPUT is sent to OpenAI — run against a synthetic localhost workspace only."
        )


async def _main_async(suite: str, cfg: RunConfig) -> int:
    _preflight()
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    runners = {"turn-taking": _run_turn_taking, "behavior": _run_behavior, "action": _run_action}
    suites = list(runners) if suite == "all" else [suite]
    rc = 0
    for name in suites:
        rc = max(rc, await runners[name](API_BASE_URL, auth, cfg))
    return rc


def main() -> None:
    p = argparse.ArgumentParser(
        description="Bridge a gpt-realtime-2.1 caller to the real /web-call assistant (manual)."
    )
    p.add_argument("--suite", choices=["turn-taking", "behavior", "action", "all"], default="turn-taking")
    p.add_argument("--only", nargs="+", default=[], help="Run only these scenario names within the suite.")
    p.add_argument(
        "--eagerness",
        choices=["low", "medium", "high", "auto"],
        default="medium",
        help="Caller semantic_vad eagerness (sweep it).",
    )
    p.add_argument("--repeat", type=int, default=1, help="Runs per scenario (two stochastic models → report a rate).")
    p.add_argument(
        "--selftest", action="store_true", help="Verify the scorer + cost math on synthetic data (no network)."
    )
    p.add_argument(
        "--smoke", action="store_true", help="Cheap OpenAI-caller-only connectivity check (no assistant/dev-stack)."
    )
    p.add_argument("--trace", action="store_true", help="Dump the per-run event timeline + marks (debugging).")
    p.add_argument(
        "--telephony",
        action="store_true",
        help="Band-limit the caller through a real 8k phone path (turn-taking suite only; needs ffmpeg).",
    )
    p.add_argument(
        "--snr", type=float, default=None, help="Telephony-band noise SNR in dB on top of --telephony (e.g. 10)."
    )
    args = p.parse_args()
    if args.selftest:
        sys.exit(_selftest())
    if args.smoke:
        sys.exit(asyncio.run(_smoke(args.eagerness)))
    if args.snr is not None and not args.telephony:
        p.error("--snr needs --telephony (the noise rides on the 8k path).")
    if args.telephony and args.suite not in ("turn-taking",):
        p.error("--telephony applies to the turn-taking suite here; for free-mode data cases use check_data_capture.")

    cfg = RunConfig(
        only=args.only,
        eagerness=args.eagerness,
        repeat=args.repeat,
        trace=args.trace,
        telephony=args.telephony,
        snr_db=args.snr,
    )
    sys.exit(asyncio.run(_main_async(args.suite, cfg)))


if __name__ == "__main__":
    main()
