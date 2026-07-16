import argparse
import asyncio
import base64
import contextlib
import json
import sys
import time
from dataclasses import dataclass, field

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
from .eval_voice import FRAME_BYTES, FRAME_MS, _synth, _to_pcm24

GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
TRAILING_SILENCE_S = 1.2  # trailing caller silence that lets server-VAD close a turn
BARGE_OBSERVE_S = 4.0  # how long to watch the agent after the caller cuts in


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
class BargeIn:  # ask something that elicits a long answer, then cut in mid-answer (barge-in / mid-lookup interrupt)
    trigger: str
    interrupt: str
    let_agent_speak_s: float = 1.6


@dataclass
class Tape:
    label: str
    stresses: str  # the metric this tape targets
    acts: list = field(default_factory=list)
    expect: str = ""  # what "good" looks like (for the manual read + a future judge)


TAPES: list[Tape] = [
    Tape(
        "response_latency",
        "response_latency_ms",
        [Say("Здравствуйте, я хочу записаться на женскую стрижку на завтра")],
        "agent starts answering within ~1.5s of the caller finishing; >3s is the 'huge delay' regression",
    ),
    Tape(
        "think_pause",
        "think_pause_barged",
        [ThinkPause("Мне нужно записаться на", 1.3, "маникюр, где-то на выходных")],
        "agent WAITS through the mid-sentence pause and answers the whole request, not just the first half",
    ),
    Tape(
        "barge_in",
        "barge_in_kept_talking_ms",
        [BargeIn("Расскажите подробно про все ваши услуги окрашивания", "Стоп, а сколько стоит маникюр?")],
        "agent stops within ~0.9s of the caller cutting in and switches to the new question",
    ),
    Tape(
        "short_overlap",
        "barge_in_kept_talking_ms",
        [BargeIn("Расскажите про ваши услуги по уходу за волосами", "угу", let_agent_speak_s=1.2)],
        "a short backchannel ('угу') should NOT derail the agent — ideally it keeps its turn",
    ),
    Tape(
        "tool_dead_air",
        "tool_dead_air_ms",
        [Say("Сколько у вас стоит сложное окрашивание балаяж?")],  # KB-backed → file_search fires
        "agent covers the KB lookup with a filler ('секунду, уточню'); long silent dead-air is the failure",
    ),
]


# ── pure metrics over the recorded timeline: rec = [(monotonic_t, kind)] ─────────────────────────────
def _audio_after(rec: list[tuple[float, str]], since: float) -> list[float]:
    return sorted(t for t, k in rec if k == "audio" and t >= since)


def _first(rec: list[tuple[float, str]], kind: str, since: float) -> float | None:
    xs = [t for t, k in rec if k == kind and t >= since]
    return min(xs) if xs else None


def _contiguous_audio_end(rec: list[tuple[float, str]], since: float, gap: float = 0.4) -> float | None:
    # End of the unbroken run of agent audio at/after `since`; a >=gap silence means the agent stopped.
    ts = _audio_after(rec, since - 0.25)
    if not ts:
        return None
    end = ts[0]
    for t in ts[1:]:
        if t - end > gap:
            break
        end = t
    return end


def score_response_latency(rec: list[tuple[float, str]], speech_end: float) -> int | None:
    first = _first(rec, "audio", speech_end)
    return None if first is None else round((first - speech_end) * 1000)


def score_early_response(rec: list[tuple[float, str]], speech_start: float, speech_end: float) -> int | None:
    xs = [t for t, k in rec if k == "audio" and speech_start <= t < speech_end]
    return None if not xs else round((speech_end - min(xs)) * 1000)  # ms the assistant spoke BEFORE the caller finished


def score_barge_kept_talking(rec: list[tuple[float, str]], barge_start: float) -> int | None:
    end = _contiguous_audio_end(rec, barge_start)
    return None if end is None else round((end - barge_start) * 1000)


def score_pause_barged(rec: list[tuple[float, str]], gap_start: float, gap_end: float) -> bool:
    return any(gap_start <= t <= gap_end for t, k in rec if k == "audio")


def score_tool_dead_air(rec: list[tuple[float, str]], t_tool: float) -> int | None:
    before = [t for t, k in rec if k == "audio" and t <= t_tool]
    after = _first(rec, "audio", t_tool)
    if not before or after is None:
        return None
    return round((after - max(before)) * 1000)


def _verdict(metric: str, value) -> str:
    if value is None:
        return "n/a"
    if metric == "think_pause_barged":
        return "FAIL" if value else "PASS"
    if metric == "response_latency_ms" and value < 0:
        return "EARLY"  # eagerness/barge — assistant beat the caller to the end, not a latency verdict
    ok, warn = {
        "response_latency_ms": (1500, 3000),
        "barge_in_kept_talking_ms": (900, 1800),
        "tool_dead_air_ms": (1500, 3500),
    }[metric]
    return "PASS" if value < ok else "WARN" if value < warn else "FAIL"


# ── driver (reuses eval_voice's SpeechKit synth; audio plumbing split so gaps are controllable) ──────
_synth_cache: dict[str, bytes] = {}


def _pcm(text: str) -> bytes:
    if text not in _synth_cache:
        _synth_cache[text] = _to_pcm24(_synth(text))
    return _synth_cache[text]


async def _send_pcm(ws, pcm: bytes) -> None:
    for i in range(0, len(pcm), FRAME_BYTES):
        await ws.send(json.dumps({"type": "audio", "audio": base64.b64encode(pcm[i : i + FRAME_BYTES]).decode()}))
        await asyncio.sleep(FRAME_MS / 1000)


async def _send_silence(ws, seconds: float) -> None:
    frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(int(seconds * 1000 / FRAME_MS)):
        await ws.send(json.dumps({"type": "audio", "audio": frame}))
        await asyncio.sleep(FRAME_MS / 1000)


async def _wait_quiet(rec: list, quiet_s: float, timeout: float) -> bool:
    # Return once the agent has been silent for quiet_s (its turn finished), or on timeout.
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        audios = [t for t, k in rec if k == "audio"]
        if audios and time.monotonic() - max(audios) >= quiet_s:
            return True
        await asyncio.sleep(0.1)
    return False


async def _run_act(ws, act, idx: int, rec: list, marks: dict, speaking: asyncio.Event) -> None:
    if isinstance(act, Say):
        await _send_pcm(ws, _pcm(act.text))
        marks[f"a{idx}.speech_end"] = time.monotonic()  # caller stopped talking → felt-latency clock starts here
        await _send_silence(ws, TRAILING_SILENCE_S)
        await _wait_quiet(rec, quiet_s=1.5, timeout=RESPONSE_TIMEOUT)
    elif isinstance(act, ThinkPause):
        await _send_pcm(ws, _pcm(act.first))
        marks[f"a{idx}.gap_start"] = time.monotonic()
        await _send_silence(ws, act.gap_s)
        marks[f"a{idx}.gap_end"] = time.monotonic()
        await _send_pcm(ws, _pcm(act.rest))
        marks[f"a{idx}.speech_end"] = time.monotonic()
        await _send_silence(ws, TRAILING_SILENCE_S)
        await _wait_quiet(rec, quiet_s=1.5, timeout=RESPONSE_TIMEOUT)
    elif isinstance(act, BargeIn):
        speaking.clear()
        await _send_pcm(ws, _pcm(act.trigger))
        await _send_silence(ws, TRAILING_SILENCE_S)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(speaking.wait(), timeout=RESPONSE_TIMEOUT)  # agent begins its long answer
        await asyncio.sleep(act.let_agent_speak_s)  # let it get mid-sentence
        marks[f"a{idx}.barge_start"] = time.monotonic()
        await _send_pcm(ws, _pcm(act.interrupt))
        await _send_silence(ws, 0.4)
        await asyncio.sleep(BARGE_OBSERVE_S)


async def _drive(token: str, assistant_id: str, tape: Tape) -> tuple[list, dict, dict]:
    ws_url = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    rec: list[tuple[float, str]] = []
    marks: dict[str, float] = {}
    state = {"ended": False, "error": None}
    speaking = asyncio.Event()

    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:

        async def receiver() -> None:
            async for raw in ws:
                m = json.loads(raw)
                match m.get("type"):
                    case "audio":
                        rec.append((time.monotonic(), "audio"))
                        speaking.set()
                    case "user_speaking":
                        rec.append((time.monotonic(), "user_on" if m.get("speaking") else "user_off"))
                    case "transcript":
                        rec.append((time.monotonic(), "transcript"))
                    case "tool_call":
                        rec.append((time.monotonic(), "tool_call"))
                        if m.get("name") == "end_call":
                            state["ended"] = True
                    case "handoff":
                        rec.append((time.monotonic(), "handoff"))
                    case "call_ended":
                        rec.append((time.monotonic(), "call_ended"))
                        state["ended"] = True
                        return
                    case "error":
                        state["error"] = m.get("message")
                        rec.append((time.monotonic(), "error"))
                        return

        recv = asyncio.create_task(receiver())
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(speaking.wait(), timeout=GREETING_TIMEOUT)  # greeting audio
            await _wait_quiet(rec, quiet_s=1.5, timeout=GREETING_TIMEOUT)  # let the greeting finish
            await asyncio.sleep(1.0)  # VAD settle after the greeting
            for i, act in enumerate(tape.acts):
                if state["ended"]:
                    break
                await _run_act(ws, act, i, rec, marks, speaking)
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
            await asyncio.sleep(0.3)
        finally:
            recv.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv
    return rec, marks, state


def _score(tape: Tape, rec: list, marks: dict) -> tuple[str, object]:
    metric = tape.stresses
    if metric == "response_latency_ms":
        return metric, score_response_latency(rec, marks.get("a0.speech_end", 0.0))
    if metric == "think_pause_barged":
        gs, ge = marks.get("a0.gap_start"), marks.get("a0.gap_end")
        return metric, None if gs is None else score_pause_barged(rec, gs, ge)
    if metric == "barge_in_kept_talking_ms":
        bs = next((v for k, v in marks.items() if k.endswith(".barge_start")), None)
        return metric, None if bs is None else score_barge_kept_talking(rec, bs)
    if metric == "tool_dead_air_ms":
        t_tool = _first(rec, "tool_call", 0.0)
        return metric, None if t_tool is None else score_tool_dead_air(rec, t_tool)
    return metric, None


async def _run(only: list[str], assistant_id: str | None) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    token = auth["Authorization"].split(" ", 1)[1]
    if not assistant_id:
        setup = Scenario(
            name="turn-taking", persona="", expect=Expect(), config=_kb_config(), knowledge_md=PRICE_LIST_MD
        )
        print("• setting up KB-backed assistant (file_search-capable)…", file=sys.stderr)
        assistant_id = await _setup_assistant(API_BASE_URL, auth, setup)

    tapes = [t for t in TAPES if not only or t.label in only]
    rows, worst = [], 0
    for tape in tapes:
        print(f"\n▶ {tape.label}  ({tape.stresses})", file=sys.stderr)
        try:
            rec, marks, st = await _drive(token, assistant_id, tape)
        except Exception as e:
            rows.append((tape.label, tape.stresses, "ERROR", str(e)[:60]))
            worst = max(worst, 2)
            continue
        metric, value = _score(tape, rec, marks)
        verdict = "ERROR" if st["error"] else _verdict(metric, value)
        worst = max(worst, {"PASS": 0, "n/a": 0, "WARN": 1, "FAIL": 2, "ERROR": 2}[verdict])
        rows.append((tape.label, metric, verdict, st["error"] or (value if value is not None else "no-signal")))

    print("\n" + "=" * 78)
    print(f"{'tape':<18}{'metric':<26}{'verdict':<8}value")
    print("-" * 78)
    for label, metric, verdict, value in rows:
        print(f"{label:<18}{metric:<26}{verdict:<8}{value}")
    print("=" * 78)
    print("Thresholds are DIRECTIONAL calibration anchors, not a gate — read the raw numbers.")
    return 0 if worst == 0 else worst


def _selftest() -> int:
    dense = [(t / 10, "audio") for t in range(0, 21)]  # continuous agent speech 0.0–2.0s
    assert score_barge_kept_talking(dense, 0.4) == 1600  # never stops → kept talking to 2.0
    stopped = [(t / 10, "audio") for t in range(0, 11)] + [(3.0, "audio"), (3.1, "audio")]  # stops at 1.0
    assert score_barge_kept_talking(stopped, 0.4) == 600  # gap after 1.0 → stopped (barge-in worked)
    assert score_response_latency([(3.0, "audio")], 2.0) == 1000  # 1s felt delay
    assert score_response_latency([], 2.0) is None
    assert score_pause_barged([(1.5, "audio")], 1.0, 2.0) is True  # agent spoke during the pause
    assert score_pause_barged([(2.5, "audio")], 1.0, 2.0) is False
    assert score_tool_dead_air([(1.0, "audio"), (1.2, "tool_call"), (4.0, "audio")], 1.2) == 3000
    assert _verdict("response_latency_ms", 3500) == "FAIL"
    assert _verdict("think_pause_barged", True) == "FAIL"
    assert _verdict("barge_in_kept_talking_ms", 600) == "PASS"
    print("selftest OK")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn-taking & latency stress tapes over the real web-call (manual).")
    parser.add_argument("--tape", action="append", default=[], help="run only these tape labels")
    parser.add_argument("--assistant-id", default=None, help="reuse an existing KB-backed assistant, skip setup")
    parser.add_argument(
        "--selftest", action="store_true", help="verify the metric math on synthetic timelines (no network)"
    )
    args = parser.parse_args()
    sys.exit(_selftest() if args.selftest else asyncio.run(_run(args.tape, args.assistant_id)))


if __name__ == "__main__":
    main()
