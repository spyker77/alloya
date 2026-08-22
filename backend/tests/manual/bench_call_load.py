import argparse
import asyncio
import base64
import contextlib
import json
import statistics
import sys
import time

import websockets

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.infrastructure.speechkit import TTS_ANSWER_TIMEOUT_SECONDS, synthesize_injected_line

from ._conversation_spec import (
    API_BASE_URL,
    APP_SUBPROTOCOL,
    TOKEN_SUBPROTOCOL_PREFIX,
    Expect,
    Scenario,
    _salon_config,
    _setup_assistant,
)
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers

PCM_RATE = 24000
FRAME_MS = 40
FRAME_BYTES = int(PCM_RATE * 2 * FRAME_MS / 1000)
TRAILING_SILENCE_S = 1.2
GREETING_TIMEOUT = 40.0
REPLY_TIMEOUT = 30.0
QUIET_S = 1.5
CALLER_VOICE = YandexVoiceEnum.ALENA.value

QUESTIONS = [
    "Здравствуйте, а сколько стоит женская стрижка?",
    "А мужская стрижка почём?",
    "Сколько идёт окрашивание в один тон?",
    "А детская стрижка есть у вас?",
    "До скольки вы сегодня работаете?",
    "А маникюр вы делаете?",
]


async def synth_clips(questions: list[str]) -> list[bytes]:
    return [
        await synthesize_injected_line(q, CALLER_VOICE, "neutral", PCM_RATE, TTS_ANSWER_TIMEOUT_SECONDS)
        for q in questions
    ]


class SessionRun:
    def __init__(self) -> None:
        self.audio_times: list[float] = []
        self.greeting_ms: int | None = None
        self.reply_ms: list[int] = []
        self.error: str | None = None
        self.ended_payload: dict = {}


async def drive_session(auth, assistant_id: str, clips: list[bytes], turns: int, gap_s: float) -> SessionRun:
    run = SessionRun()
    token = auth["Authorization"].removeprefix("Bearer ")
    url = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    started = time.monotonic()

    async with websockets.connect(
        url,
        subprotocols=[f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL],
        max_size=None,
    ) as ws:

        async def recv() -> None:
            async for raw in ws:
                m = json.loads(raw)
                t = time.monotonic()
                match m.get("type"):
                    case "audio":
                        run.audio_times.append(t)
                    case "error":
                        run.error = m.get("message")
                        return
                    case "call_ended":
                        run.ended_payload = m
                        return

        async def last_audio() -> float:
            return run.audio_times[-1] if run.audio_times else 0.0

        async def wait_quiet(timeout: float) -> bool:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                last = await last_audio()
                if last and time.monotonic() - last >= QUIET_S:
                    return True
                await asyncio.sleep(0.1)
            return False

        async def stream(pcm: bytes) -> float:
            for i in range(0, len(pcm), FRAME_BYTES):
                await ws.send(
                    json.dumps(
                        {
                            "type": "audio",
                            "audio": base64.b64encode(pcm[i : i + FRAME_BYTES]).decode(),
                        }
                    )
                )
                await asyncio.sleep(FRAME_MS / 1000)
            silence = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
            end = time.monotonic()
            for _ in range(int(TRAILING_SILENCE_S * 1000 / FRAME_MS)):
                await ws.send(json.dumps({"type": "audio", "audio": silence}))
                await asyncio.sleep(FRAME_MS / 1000)
            return end

        recv_task = asyncio.create_task(recv())
        try:
            await wait_quiet(GREETING_TIMEOUT)
            if run.audio_times:
                run.greeting_ms = int((run.audio_times[0] - started) * 1000)
            for turn in range(turns):
                if run.error:
                    break
                clip = clips[turn % len(clips)]
                speech_end = await stream(clip)
                first_after = None
                deadline = time.monotonic() + REPLY_TIMEOUT
                while time.monotonic() < deadline:
                    first_after = next((t for t in run.audio_times if t > speech_end), None)
                    if first_after is not None:
                        break
                    await asyncio.sleep(0.05)
                if first_after is None:
                    run.reply_ms.append(-1)
                else:
                    run.reply_ms.append(int((first_after - speech_end) * 1000))
                    await wait_quiet(REPLY_TIMEOUT)
                if gap_s:
                    await asyncio.sleep(gap_s)
            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(recv_task, timeout=10.0)
        finally:
            recv_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv_task
    return run


def _fmt_dist(values: list[int]) -> str:
    ok = [v for v in values if v >= 0]
    misses = sum(1 for v in values if v < 0)
    if not ok:
        return f"no replies ({misses} missed)"
    med = int(statistics.median(ok))
    p95 = int(sorted(ok)[max(0, int(len(ok) * 0.95) - 1)])
    tail = f"  missed={misses}" if misses else ""
    return f"median={med}ms p95={p95}ms max={max(ok)}ms n={len(ok)}{tail}"


async def run_concurrency(auth, assistant_id: str, clips: list[bytes], fleet: list[int]) -> int:
    worst = 0
    for n in fleet:
        auth.refresh_if_needed()
        print(f"\n▶ N={n} simultaneous calls")
        runs = await asyncio.gather(
            *(drive_session(auth, assistant_id, clips[:1], 1, 0.0) for _ in range(n)),
            return_exceptions=True,
        )
        good = [r for r in runs if isinstance(r, SessionRun)]
        crashed = len(runs) - len(good)
        errors = sum(1 for r in good if r.error)
        greetings = [r.greeting_ms for r in good if r.greeting_ms is not None]
        replies = [v for r in good for v in r.reply_ms]
        print(f"  crashed={crashed} errored={errors}")
        if greetings:
            print(f"  greeting: {_fmt_dist(greetings)}")
        print(f"  reply:    {_fmt_dist(replies)}")
        if crashed or errors or any(v < 0 for v in replies):
            worst = 1
    return worst


async def run_endurance(auth, assistant_id: str, clips: list[bytes], minutes: float) -> int:
    turns = max(1, int(minutes * 60 / 25))
    print(f"▶ endurance: {minutes:.0f} min ≈ {turns} turns")
    run = await drive_session(auth, assistant_id, clips, turns, gap_s=8.0)
    for i, v in enumerate(run.reply_ms):
        print(f"  turn {i + 1:>2}: {'MISSED' if v < 0 else f'{v}ms'}")
    print(f"  greeting: {run.greeting_ms}ms   error: {run.error!r}")
    half = len(run.reply_ms) // 2
    early = [v for v in run.reply_ms[:half] if v >= 0]
    late = [v for v in run.reply_ms[half:] if v >= 0]
    if early and late:
        drift = statistics.median(late) - statistics.median(early)
        print(
            f"  drift: first-half median {int(statistics.median(early))}ms → second-half {int(statistics.median(late))}ms ({int(drift):+d}ms)"
        )
    payload = run.ended_payload
    if payload:
        print(f"  compensations: {payload.get('compensations')}")
    missed = sum(1 for v in run.reply_ms if v < 0)
    return 1 if (run.error or missed) else 0


async def main_async(mode: str, fleet: list[int], minutes: float) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    scenario = Scenario(name="bench-load", persona="", expect=Expect(), config=_salon_config())
    assistant_id = await _setup_assistant(API_BASE_URL, auth, scenario)
    print("• synthesising caller clips…", file=sys.stderr)
    clips = await synth_clips(QUESTIONS)
    if mode == "concurrency":
        return await run_concurrency(auth, assistant_id, clips, fleet)
    return await run_endurance(auth, assistant_id, clips, minutes)


def main() -> None:
    p = argparse.ArgumentParser(description="Latency under load / over time on the real /web-call (manual).")
    p.add_argument("--mode", choices=["concurrency", "endurance"], default="concurrency")
    p.add_argument("--fleet", type=int, nargs="+", default=[1, 4, 8], help="Concurrency steps.")
    p.add_argument("--minutes", type=float, default=12.0, help="Endurance call length.")
    args = p.parse_args()
    if not CONFIG.YANDEX_API_KEY:
        sys.exit("YANDEX_API_KEY required (assistant leg + caller clips are SpeechKit).")
    sys.exit(asyncio.run(main_async(args.mode, args.fleet, args.minutes)))


if __name__ == "__main__":
    main()
