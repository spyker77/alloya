"""VAD mode comparison benchmark: server_vad vs semantic_vad.

Streams identical TTS-generated speech through OpenAI's Realtime API
with different VAD configurations to compare turn detection behaviour.

Measures per turn:
  vad_tail_ms   — last speech frame sent → speech_stopped event
  inference_ms  — speech_stopped → first response audio delta
  total_ms      — last speech frame → first response audio delta

Also runs a "paused speech" scenario to detect false-positive interruptions
(VAD firing mid-sentence during a natural pause).

Architecture:
  1. Pre-generate audio clips via OpenAI TTS (pcm16 24kHz)
  2. For each VAD config, open an OpenAI Realtime WebSocket session
  3. Stream each clip as user speech, paced at real-time
  4. Measure speech_stopped timing and response latency
  5. Compare across configs

Usage:
    # Default: test current (server_vad) vs semantic_vad medium/high
    python bench_vad_modes.py

    # Quick: fewer rounds
    python bench_vad_modes.py --rounds 1

    # All configs
    python bench_vad_modes.py --configs all

    # Specific configs
    python bench_vad_modes.py --configs server_vad_0.5 semantic_medium

    # Russian language questions
    python bench_vad_modes.py --language russian

Requires:
    - OPENAI_API_KEY environment variable
    - websockets, httpx packages (already in project deps)
"""

import argparse
import asyncio
import base64
import contextlib
import json
import math
import os
import statistics
import sys
import time
from dataclasses import dataclass, field

import httpx
import websockets

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
WS_URL = "wss://api.openai.com/v1/realtime"
TTS_URL = "https://api.openai.com/v1/audio/speech"
DEFAULT_MODEL = "gpt-realtime-1.5"

# PCM16 24kHz mono — native format for both TTS and Realtime API.
SAMPLE_RATE = 24000
BYTES_PER_SAMPLE = 2
FRAME_MS = 20
FRAME_BYTES = SAMPLE_RATE * BYTES_PER_SAMPLE * FRAME_MS // 1000  # 960

# After sending speech, send silence so VAD can detect end-of-speech.
TRAILING_SILENCE_MS = 5000

# Pause between turns (let model finish responding).
INTER_TURN_PAUSE = 2.0

# ---------------------------------------------------------------------------
# VAD configurations to benchmark
# ---------------------------------------------------------------------------

VAD_CONFIGS: dict[str, dict] = {
    "server_vad_0.5": {
        "type": "server_vad",
        "threshold": 0.5,
        "prefix_padding_ms": 300,
        "silence_duration_ms": 200,
    },
    "server_vad_0.7": {
        "type": "server_vad",
        "threshold": 0.7,
        "prefix_padding_ms": 300,
        "silence_duration_ms": 200,
    },
    "semantic_low": {"type": "semantic_vad", "eagerness": "low"},
    "semantic_medium": {"type": "semantic_vad", "eagerness": "medium"},
    "semantic_high": {"type": "semantic_vad", "eagerness": "high"},
}

DEFAULT_CONFIGS = ["server_vad_0.5", "semantic_medium", "semantic_high"]

# ---------------------------------------------------------------------------
# Test questions
# ---------------------------------------------------------------------------

RESPONDER_SYSTEM = (
    "You are a phone assistant for the restaurant «Золотой олень», a traditional "
    "Russian restaurant. Opening hours: Monday–Saturday 11:30–23:00, Sunday "
    "closed. Menu highlights: veal schnitzel 1690 rubles, pork knuckle 1490 rubles, "
    "apple strudel 590 rubles. Reservations available for up to 8 people. "
    "Keep answers concise and natural. Answer in the language the caller uses."
)

QUESTIONS: dict[str, list[str]] = {
    "english": [
        "What time do you close on Saturday?",
        "How much does the veal schnitzel cost?",
        "Can I make a reservation for four people tomorrow evening?",
    ],
    "russian": [
        "Во сколько вы закрываетесь в субботу?",
        "Сколько у вас стоит телячий шницель?",
        "Можно ли забронировать столик на четверых на завтра вечером?",
    ],
}

# Paused speech: parts joined with 800ms silence gaps.
# server_vad may fire during the pause (false positive).
# semantic_vad should wait for the complete thought.
PAUSE_SILENCE_MS = 800

PAUSE_PARTS: dict[str, list[tuple[str, ...]]] = {
    "english": [
        ("I was wondering about", "the schnitzel", "how much does it cost?"),
        ("I'd like to book a table", "for about four people", "maybe tomorrow evening?"),
    ],
    "russian": [
        ("Я хотел спросить", "про шницель", "сколько он у вас стоит?"),
        ("Я бы хотел забронировать столик", "на четверых", "может быть завтра вечером?"),
    ],
}


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class TurnMetrics:
    question: str = ""
    is_pause_test: bool = False
    # Timestamps (monotonic).
    first_frame_at: float = 0.0
    last_frame_at: float = 0.0
    speech_started_at: float = 0.0
    speech_stopped_at: float = 0.0
    first_response_at: float = 0.0
    response_done_at: float = 0.0
    # Transcripts.
    user_transcript: str = ""
    response_transcript: str = ""
    # False positives (pause test only).
    false_stops: int = 0

    @property
    def vad_tail_ms(self) -> float | None:
        """Time from last speech frame to VAD speech_stopped."""
        if self.speech_stopped_at and self.last_frame_at:
            return (self.speech_stopped_at - self.last_frame_at) * 1000
        return None

    @property
    def inference_ms(self) -> float | None:
        """Time from speech_stopped to first response audio."""
        if self.first_response_at and self.speech_stopped_at:
            return (self.first_response_at - self.speech_stopped_at) * 1000
        return None

    @property
    def total_ms(self) -> float | None:
        """Time from last speech frame to first response audio."""
        if self.first_response_at and self.last_frame_at:
            return (self.first_response_at - self.last_frame_at) * 1000
        return None


@dataclass
class ConfigResult:
    config_name: str
    vad_config: dict
    turns: list[TurnMetrics] = field(default_factory=list)
    pause_turns: list[TurnMetrics] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# TTS audio generation
# ---------------------------------------------------------------------------


def generate_speech(text: str, voice: str = "echo") -> bytes:
    """Generate PCM16 24kHz mono audio via OpenAI TTS API."""
    label = f'"{text[:55]}..."' if len(text) > 55 else f'"{text}"'
    print(f"    TTS: {label}")

    resp = httpx.post(
        TTS_URL,
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
        json={
            "model": "tts-1",
            "voice": voice,
            "input": text,
            "response_format": "pcm",
        },
        timeout=30,
    )
    resp.raise_for_status()

    duration_ms = len(resp.content) / (SAMPLE_RATE * BYTES_PER_SAMPLE) * 1000
    print(f"         {len(resp.content):,} bytes, {duration_ms:.0f}ms")
    return resp.content


def make_silence(duration_ms: int) -> bytes:
    """Generate silence as PCM16 zeros."""
    return b"\x00" * int(SAMPLE_RATE * BYTES_PER_SAMPLE * duration_ms / 1000)


def generate_paused_speech(parts: tuple[str, ...], voice: str = "echo") -> bytes:
    """Generate speech with silence gaps between parts."""
    silence = make_silence(PAUSE_SILENCE_MS)
    audio = b""
    for i, part in enumerate(parts):
        audio += generate_speech(part, voice)
        if i < len(parts) - 1:
            audio += silence
    total_ms = len(audio) / (SAMPLE_RATE * BYTES_PER_SAMPLE) * 1000
    print(f"         Combined: {total_ms:.0f}ms with {len(parts) - 1} pause(s)")
    return audio


# ---------------------------------------------------------------------------
# Audio framing helpers
# ---------------------------------------------------------------------------


def split_frames(audio: bytes) -> list[bytes]:
    """Split PCM16 audio into 20ms frames, padding the last if needed."""
    frames = []
    for i in range(0, len(audio), FRAME_BYTES):
        chunk = audio[i : i + FRAME_BYTES]
        if len(chunk) < FRAME_BYTES:
            chunk += b"\x00" * (FRAME_BYTES - len(chunk))
        frames.append(chunk)
    return frames


SILENCE_FRAME_B64 = base64.b64encode(b"\x00" * FRAME_BYTES).decode()


# ---------------------------------------------------------------------------
# Realtime API session
# ---------------------------------------------------------------------------


async def open_realtime_session(model: str, vad_config: dict):
    """Open WebSocket, wait for session.created, configure session."""
    ws = await websockets.connect(
        f"{WS_URL}?model={model}",
        additional_headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "OpenAI-Beta": "realtime=v1",
        },
    )

    # Wait for session.created.
    raw = await asyncio.wait_for(ws.recv(), timeout=15)
    event = json.loads(raw)
    if event.get("type") != "session.created":
        raise RuntimeError(f"Expected session.created, got {event.get('type')}: {event}")

    # Send session.update with VAD config.
    session_update = {
        "type": "session.update",
        "session": {
            "modalities": ["audio", "text"],
            "instructions": RESPONDER_SYSTEM,
            "voice": "alloy",
            "turn_detection": vad_config,
            "input_audio_transcription": {"model": "whisper-1"},
        },
    }
    await ws.send(json.dumps(session_update))

    # Wait for session.updated.
    raw = await asyncio.wait_for(ws.recv(), timeout=10)
    event = json.loads(raw)
    if event.get("type") != "session.updated":
        raise RuntimeError(f"Expected session.updated, got {event.get('type')}: {event}")

    return ws


async def run_turn(
    ws,
    audio_bytes: bytes,
    metrics: TurnMetrics,
    is_pause_test: bool = False,
) -> None:
    """Stream audio to the session, measure VAD timing and response latency."""
    frames = split_frames(audio_bytes)
    got_response_done = asyncio.Event()
    sending_speech = True  # True while we are sending speech (not trailing silence)

    async def listener():
        nonlocal sending_speech
        while not got_response_done.is_set():
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
            except TimeoutError:
                continue
            except websockets.exceptions.ConnectionClosed:
                break

            event = json.loads(raw)
            etype = event.get("type", "")
            now = time.monotonic()

            if etype == "input_audio_buffer.speech_started":
                if not metrics.speech_started_at:
                    metrics.speech_started_at = now

            elif etype == "input_audio_buffer.speech_stopped":
                # If we're still sending speech frames, this is a false stop
                # (the VAD fired during a mid-sentence pause).
                if sending_speech and is_pause_test:
                    metrics.false_stops += 1
                # Always update to track the latest (final) speech_stopped.
                metrics.speech_stopped_at = now
                # Reset first_response_at for the new response cycle.
                metrics.first_response_at = 0.0

            elif etype == "response.audio.delta":
                if not metrics.first_response_at:
                    metrics.first_response_at = now

            elif etype == "conversation.item.input_audio_transcription.completed":
                transcript = event.get("transcript", "")
                if transcript:
                    metrics.user_transcript = transcript

            elif etype == "response.audio_transcript.done":
                metrics.response_transcript += event.get("transcript", "")

            elif etype == "response.done":
                metrics.response_done_at = now
                got_response_done.set()

            elif etype == "error":
                err = event.get("error", {})
                print(f"    ERROR: {err.get('message', event)}")
                got_response_done.set()

    listen_task = asyncio.create_task(listener())

    try:
        # Stream speech frames at real-time pace.
        metrics.first_frame_at = time.monotonic()
        for frame in frames:
            payload = json.dumps(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(frame).decode(),
                }
            )
            await ws.send(payload)
            await asyncio.sleep(FRAME_MS / 1000)

        metrics.last_frame_at = time.monotonic()
        sending_speech = False

        # Send trailing silence so VAD can detect end-of-speech.
        n_silence = TRAILING_SILENCE_MS // FRAME_MS
        for _ in range(n_silence):
            await ws.send(
                json.dumps(
                    {
                        "type": "input_audio_buffer.append",
                        "audio": SILENCE_FRAME_B64,
                    }
                )
            )
            await asyncio.sleep(FRAME_MS / 1000)

        # Wait for response to complete (or timeout).
        try:
            await asyncio.wait_for(got_response_done.wait(), timeout=20)
        except TimeoutError:
            print("    TIMEOUT: no response within 20s after speech")

    finally:
        listen_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listen_task


# ---------------------------------------------------------------------------
# Benchmark one VAD config
# ---------------------------------------------------------------------------


async def benchmark_config(
    config_name: str,
    vad_config: dict,
    qa_clips: list[tuple[str, bytes]],
    pause_clips: list[tuple[str, bytes]],
    model: str,
    rounds: int,
) -> ConfigResult:
    """Run all turns for one VAD config across N rounds."""
    result = ConfigResult(config_name=config_name, vad_config=vad_config)

    for r in range(1, rounds + 1):
        label = f"[{r}/{rounds}]" if rounds > 1 else ""
        print(f"\n  {label} Config: {config_name}")

        try:
            ws = await open_realtime_session(model, vad_config)
        except Exception as e:
            msg = f"Failed to open session: {e}"
            print(f"    {msg}")
            result.errors.append(msg)
            continue

        try:
            # Regular Q&A turns.
            for question, audio in qa_clips:
                metrics = TurnMetrics(question=question)
                print(f'    Q: "{question}"')

                await run_turn(ws, audio, metrics)

                _print_turn_summary(metrics)
                result.turns.append(metrics)

                await asyncio.sleep(INTER_TURN_PAUSE)

            # Paused speech turns.
            for question, audio in pause_clips:
                metrics = TurnMetrics(question=question, is_pause_test=True)
                print(f'    Q (paused): "{question}"')

                await run_turn(ws, audio, metrics, is_pause_test=True)

                _print_turn_summary(metrics, show_false_stops=True)
                result.pause_turns.append(metrics)

                await asyncio.sleep(INTER_TURN_PAUSE)

        except Exception as e:
            msg = f"Error during turns: {e}"
            print(f"    {msg}")
            result.errors.append(msg)
        finally:
            with contextlib.suppress(Exception):
                await ws.close()

        if r < rounds:
            print("    Waiting 5s before next round...")
            await asyncio.sleep(5)

    return result


def _print_turn_summary(m: TurnMetrics, show_false_stops: bool = False) -> None:
    vad = f"{m.vad_tail_ms:.0f}ms" if m.vad_tail_ms is not None else "N/A"
    inf = f"{m.inference_ms:.0f}ms" if m.inference_ms is not None else "N/A"
    total = f"{m.total_ms:.0f}ms" if m.total_ms is not None else "N/A"
    line = f"      VAD tail: {vad}  Inference: {inf}  Total: {total}"
    if show_false_stops:
        line += f"  False stops: {m.false_stops}"
    print(line)
    if m.user_transcript:
        print(f'      Heard: "{m.user_transcript[:80]}"')


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

W = 96


def _hline(char: str = "=") -> str:
    return f"+{char * W}+"


def _row(text: str) -> str:
    return f"|  {text:<{W - 2}}|"


def pctl(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[f] * (c - k) + s[c] * (k - f)


def ci95(values: list[float]) -> tuple[float, float]:
    n = len(values)
    if n < 2:
        m = values[0] if values else 0.0
        return m, m
    m = statistics.mean(values)
    se = statistics.stdev(values) / math.sqrt(n)
    t_vals = {2: 12.71, 3: 4.30, 4: 3.18, 5: 2.78, 6: 2.57, 7: 2.45, 8: 2.36, 9: 2.31, 10: 2.26}
    t = t_vals.get(n, 2.26 if n <= 15 else 2.09 if n <= 20 else 2.0 if n <= 30 else 1.96)
    return m - t * se, m + t * se


def print_report(results: list[ConfigResult]) -> None:
    """Print comparison report across all VAD configurations."""
    print(f"\n{_hline()}")
    print(f"|{'VAD MODE COMPARISON BENCHMARK':^{W}}|")
    print(_hline())

    # ── Methodology ──
    print(_row(""))
    print(_row("Methodology:"))
    print(_row("  Pre-generated TTS audio streamed at real-time pace via direct WebSocket."))
    print(_row("  vad_tail_ms  = last speech frame sent -> speech_stopped event"))
    print(_row("  inference_ms = speech_stopped -> first response audio delta"))
    print(_row("  total_ms     = last speech frame -> first response audio delta"))
    print(_row("  false_stops  = speech_stopped fired during mid-sentence pause (pause test)"))
    print(_row(""))
    print(_row("  Lower vad_tail_ms = faster turn detection after speech ends."))
    print(_row("  Fewer false_stops = better handling of natural pauses/hesitations."))
    print(_row(""))
    print(_hline("-"))

    # ── Per-config detail ──
    for res in results:
        vad_type = res.vad_config.get("type", "?")
        vad_detail = ""
        if vad_type == "server_vad":
            vad_detail = f"threshold={res.vad_config.get('threshold')}, silence_duration={res.vad_config.get('silence_duration_ms')}ms"
        elif vad_type == "semantic_vad":
            vad_detail = f"eagerness={res.vad_config.get('eagerness')}"

        print(_row(""))
        print(_row(f"CONFIG: {res.config_name}  ({vad_detail})"))
        print(_row("-" * (W - 4)))

        # Q&A turns.
        if res.turns:
            vad_vals = [t.vad_tail_ms for t in res.turns if t.vad_tail_ms is not None]
            inf_vals = [t.inference_ms for t in res.turns if t.inference_ms is not None]
            total_vals = [t.total_ms for t in res.turns if t.total_ms is not None]

            n = len(res.turns)
            n_valid = len(total_vals)
            print(_row(f"  Q&A Turns: {n} total, {n_valid} with valid timing"))
            print(_row(""))

            if total_vals:
                print(_row(f"  {'':18} {'VAD Tail':>10} {'Inference':>10} {'Total':>10}"))
                print(_row(f"  {'':18} {'─' * 10} {'─' * 10} {'─' * 10}"))

                for label, fn in [
                    ("Min", min),
                    ("P25", lambda v: pctl(v, 25)),
                    ("Median", lambda v: pctl(v, 50)),
                    ("Mean", lambda v: statistics.mean(v)),
                    ("P75", lambda v: pctl(v, 75)),
                    ("P95", lambda v: pctl(v, 95)),
                    ("Max", max),
                ]:
                    v = fn(vad_vals) if vad_vals else 0
                    i = fn(inf_vals) if inf_vals else 0
                    t = fn(total_vals) if total_vals else 0
                    print(_row(f"  {label:<18} {v:>9.0f}ms {i:>9.0f}ms {t:>9.0f}ms"))

                if len(total_vals) >= 2:
                    lo, hi = ci95(total_vals)
                    print(_row(f"  {'95% CI (total)':<18} [{lo:.0f}ms, {hi:.0f}ms]"))

            # Per-turn transcript.
            print(_row(""))
            print(_row("  Transcripts:"))
            for t in res.turns:
                heard = t.user_transcript[:60] if t.user_transcript else "(none)"
                total = f"{t.total_ms:.0f}ms" if t.total_ms is not None else "N/A"
                print(_row(f"    [{total:>7}] {heard}"))

        # Pause test turns.
        if res.pause_turns:
            print(_row(""))
            print(_row("  PAUSED SPEECH TEST:"))

            total_false = sum(t.false_stops for t in res.pause_turns)
            n_pause = len(res.pause_turns)
            print(_row(f"    {n_pause} utterances, {total_false} total false stops"))

            for t in res.pause_turns:
                heard = t.user_transcript[:55] if t.user_transcript else "(none)"
                total = f"{t.total_ms:.0f}ms" if t.total_ms is not None else "N/A"
                marker = " !! FALSE STOP" if t.false_stops > 0 else ""
                print(_row(f"    [{total:>7}] stops={t.false_stops}{marker}  {heard}"))

        if res.errors:
            print(_row(""))
            print(_row(f"  ERRORS: {len(res.errors)}"))
            for err in res.errors:
                print(_row(f"    {err}"))

        print(_row(""))

    # ── Comparison table ──
    print(_hline())
    print(f"|{'COMPARISON SUMMARY':^{W}}|")
    print(_hline())
    print(_row(""))

    # Header.
    name_w = 22
    header = f"  {'Config':<{name_w}} {'VAD Tail':>9} {'Inference':>10} {'Total':>9} {'FalseStops':>11}"
    print(_row(header))
    print(_row(f"  {'─' * name_w} {'─' * 9} {'─' * 10} {'─' * 9} {'─' * 11}"))

    for res in results:
        total_vals = [t.total_ms for t in res.turns if t.total_ms is not None]
        vad_vals = [t.vad_tail_ms for t in res.turns if t.vad_tail_ms is not None]
        inf_vals = [t.inference_ms for t in res.turns if t.inference_ms is not None]
        false_stops = sum(t.false_stops for t in res.pause_turns)

        med_vad = f"{pctl(vad_vals, 50):.0f}ms" if vad_vals else "N/A"
        med_inf = f"{pctl(inf_vals, 50):.0f}ms" if inf_vals else "N/A"
        med_total = f"{pctl(total_vals, 50):.0f}ms" if total_vals else "N/A"
        fs = str(false_stops) if res.pause_turns else "N/A"

        print(_row(f"  {res.config_name:<{name_w}} {med_vad:>9} {med_inf:>10} {med_total:>9} {fs:>11}"))

    print(_row(""))

    # ── Recommendation ──
    print(_hline())
    print(f"|{'ANALYSIS':^{W}}|")
    print(_hline())
    print(_row(""))

    # Find best config by total median.
    best_total = None
    best_name = ""
    fewest_false = None
    fewest_name = ""

    for res in results:
        total_vals = [t.total_ms for t in res.turns if t.total_ms is not None]
        if total_vals:
            med = pctl(total_vals, 50)
            if best_total is None or med < best_total:
                best_total = med
                best_name = res.config_name

        if res.pause_turns:
            fs = sum(t.false_stops for t in res.pause_turns)
            if fewest_false is None or fs < fewest_false:
                fewest_false = fs
                fewest_name = res.config_name

    if best_name:
        print(_row(f"  Fastest total turn-around (median):  {best_name}  ({best_total:.0f}ms)"))
    if fewest_name:
        print(_row(f"  Fewest false stops (paused speech):  {fewest_name}  ({fewest_false} stops)"))

    # Compare server_vad vs semantic_vad.
    server_totals = []
    semantic_totals = []
    for res in results:
        vals = [t.total_ms for t in res.turns if t.total_ms is not None]
        if not vals:
            continue
        if res.vad_config.get("type") == "server_vad":
            server_totals.extend(vals)
        else:
            semantic_totals.extend(vals)

    if server_totals and semantic_totals:
        s_med = pctl(server_totals, 50)
        sem_med = pctl(semantic_totals, 50)
        delta = sem_med - s_med
        direction = "faster" if delta < 0 else "slower"
        print(_row(f"  semantic_vad vs server_vad median total: {delta:+.0f}ms ({abs(delta):.0f}ms {direction})"))

    server_false = sum(
        t.false_stops for r in results if r.vad_config.get("type") == "server_vad" for t in r.pause_turns
    )
    semantic_false = sum(
        t.false_stops for r in results if r.vad_config.get("type") == "semantic_vad" for t in r.pause_turns
    )
    if any(r.pause_turns for r in results):
        print(_row(f"  False stops — server_vad: {server_false}  semantic_vad: {semantic_false}"))

    print(_row(""))
    print(_row("  Recommendation:"))
    if fewest_false is not None and fewest_false == 0 and semantic_false == 0 and server_false > 0:
        print(_row("    semantic_vad eliminates false stops on paused speech — strong candidate."))
    elif semantic_false == server_false:
        print(_row("    Both modes show similar false-stop behaviour."))
    print(_row("    Run with --rounds 5+ for statistically significant results."))
    print(_row(""))
    print(_hline())
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


async def async_main(args: argparse.Namespace) -> int:
    if not OPENAI_API_KEY:
        print("ERROR: OPENAI_API_KEY environment variable is required")
        return 1

    language = args.language
    model = args.model
    rounds = args.rounds

    if "all" in args.configs:
        config_names = list(VAD_CONFIGS.keys())
    else:
        config_names = args.configs
        for name in config_names:
            if name not in VAD_CONFIGS:
                print(f"ERROR: Unknown config '{name}'. Available: {list(VAD_CONFIGS.keys())}")
                return 1

    print("=" * 70)
    print("  VAD Mode Comparison Benchmark")
    print("=" * 70)
    print(f"  Model:    {model}")
    print(f"  Language: {language}")
    print(f"  Configs:  {', '.join(config_names)}")
    print(f"  Rounds:   {rounds}")
    print()

    # ── Pre-generate TTS audio ──
    print("  Generating TTS audio clips...")
    questions = QUESTIONS.get(language, QUESTIONS["english"])
    pause_parts = PAUSE_PARTS.get(language, PAUSE_PARTS["english"])

    qa_clips: list[tuple[str, bytes]] = []
    for q in questions:
        audio = generate_speech(q)
        qa_clips.append((q, audio))

    pause_clips: list[tuple[str, bytes]] = []
    for parts in pause_parts:
        full_text = " ".join(parts)
        audio = generate_paused_speech(parts)
        pause_clips.append((full_text, audio))

    print(f"\n  {len(qa_clips)} Q&A clips + {len(pause_clips)} pause clips ready")

    # ── Run benchmarks ──
    all_results: list[ConfigResult] = []

    for i, config_name in enumerate(config_names):
        vad_config = VAD_CONFIGS[config_name]
        result = await benchmark_config(
            config_name,
            vad_config,
            qa_clips,
            pause_clips,
            model,
            rounds,
        )
        all_results.append(result)

        if i < len(config_names) - 1:
            print("\n  Waiting 5s before next config...")
            await asyncio.sleep(5)

    # ── Report ──
    print_report(all_results)

    has_data = any(r.turns for r in all_results)
    return 0 if has_data else 1


def main():
    parser = argparse.ArgumentParser(
        description="Compare server_vad vs semantic_vad on OpenAI Realtime API",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--configs",
        nargs="+",
        default=DEFAULT_CONFIGS,
        help=f"VAD configs to test (default: {' '.join(DEFAULT_CONFIGS)}). Use 'all' for all configs.",
    )
    parser.add_argument("--rounds", type=int, default=3, help="Rounds per config (default: 3)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Realtime model (default: {DEFAULT_MODEL})")
    parser.add_argument(
        "--language",
        choices=["english", "russian"],
        default="english",
        help="Language for test questions (default: english)",
    )
    args = parser.parse_args()

    exit_code = asyncio.run(async_main(args))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
