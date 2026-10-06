import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from pathlib import Path

import uvicorn
from scripts.check_test_environment import require_test_environment

from src.config import CONFIG
from src.enums.assistant import YandexVoiceEnum
from src.infrastructure.db import engine
from src.infrastructure.speechkit import TTS_ANSWER_TIMEOUT_SECONDS, synthesize_injected_line

from ._conversation_spec import Expect, Scenario, _salon_config, _setup_assistant
from ._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers
from ._load_profile import SAMPLE_INTERVAL, LoadProfile
from ._web_call import PCM_RATE, WebCall, bearer_token, web_call

TRAILING_SILENCE_S = 1.2
GREETING_TIMEOUT = 40.0
REPLY_TIMEOUT = 30.0
QUIET_S = 1.5
END_TIMEOUT = 10.0
CALLER_VOICE = YandexVoiceEnum.IRINA.value
MAX_CALLER_PCM_BYTES = PCM_RATE * 2 * 60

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
        self.greeting_ms: int | None = None
        self.reply_ms: list[int] = []
        self.error: str | None = None
        self.ended_payload: dict = {}


def quiet(call: WebCall) -> bool:
    last = call.last_audio_at()
    return last is not None and time.monotonic() - last >= QUIET_S


async def drive_session(
    auth,
    assistant_id: str,
    clips: list[bytes],
    turns: int,
    gap_s: float,
    base_url: str,
) -> SessionRun:
    run = SessionRun()
    async with web_call(bearer_token(auth), assistant_id, base_url) as call:
        await call.wait_until(quiet, GREETING_TIMEOUT)
        first_audio = call.first_audio_after(0.0)
        if first_audio is not None:
            run.greeting_ms = int((first_audio - call.started) * 1000)
        for turn in range(turns):
            if call.error:
                break
            speech_end = await call.send_pcm(clips[turn % len(clips)])
            await call.send_silence(TRAILING_SILENCE_S)
            replied = await call.wait_audio_after(speech_end, REPLY_TIMEOUT)
            if not replied:
                run.reply_ms.append(-1)
            else:
                run.reply_ms.append(int((call.first_audio_after(speech_end) - speech_end) * 1000))
                await call.wait_until(quiet, REPLY_TIMEOUT)
            if gap_s:
                await asyncio.sleep(gap_s)
        await call.end(END_TIMEOUT)
    run.error = call.error
    run.ended_payload = call.ended_frame or {}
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


async def run_concurrency(auth, assistant_id: str, clips: list[bytes], fleet: list[int], base_url: str) -> int:
    worst = 0
    for n in fleet:
        auth.refresh_if_needed()
        print(f"\n▶ N={n} simultaneous calls")
        runs = await asyncio.gather(
            *(drive_session(auth, assistant_id, clips[:1], 1, 0.0, base_url) for _ in range(n)),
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


async def run_endurance(auth, assistant_id: str, clips: list[bytes], minutes: float, base_url: str) -> int:
    turns = max(1, int(minutes * 60 / 25))
    print(f"▶ endurance: {minutes:.0f} min ≈ {turns} turns")
    run = await drive_session(auth, assistant_id, clips, turns, 8.0, base_url)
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


async def main_async(
    mode: str,
    fleet: list[int],
    minutes: float,
    base_url: str,
    assistant_id: str | None,
    caller_pcm: Path | None,
) -> int:
    clips = None
    if caller_pcm is not None:
        with caller_pcm.open("rb") as source:
            clip = source.read(MAX_CALLER_PCM_BYTES + 1)
        if not clip or len(clip) % 2 or len(clip) > MAX_CALLER_PCM_BYTES:
            raise ValueError("Caller PCM must be nonempty PCM16, 24 kHz mono, at most 60 seconds")
        clips = [clip]
    check_server(base_url)
    auth = get_auth_headers(base_url, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    if assistant_id is None:
        scenario = Scenario(name="bench-load", persona="", expect=Expect(), config=_salon_config())
        assistant_id = await _setup_assistant(base_url, auth, scenario)
    if clips is None:
        print("• synthesising caller clips…", file=sys.stderr)
        clips = await synth_clips(QUESTIONS)
    print("Client timings measure received audio; server diagnostics require a separate serve-profile process")
    if mode == "concurrency":
        return await run_concurrency(auth, assistant_id, clips, fleet, base_url)
    return await run_endurance(auth, assistant_id, clips, minutes, base_url)


async def serve_profile(server, output: Path, seconds: float) -> int:
    profile = LoadProfile(engine.sync_engine, SAMPLE_INTERVAL)

    async def stop() -> None:
        await asyncio.sleep(seconds)
        server.should_exit = True

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as report_file:
        completed = False
        entered = False
        try:
            async with profile:
                entered = True
                timer = asyncio.create_task(stop())
                try:
                    await server.serve()
                    completed = bool(server.started)
                finally:
                    timer.cancel()
                    await asyncio.gather(timer, return_exceptions=True)
        finally:
            report = profile.report()
            profile_completed = entered and report["hooks_restored"] and not report["monitor_failed"]
            json.dump(
                {
                    **report,
                    "server_started": bool(server.started),
                    "server_completed": completed,
                    "profile_completed": profile_completed,
                },
                report_file,
                indent=2,
            )
            report_file.write("\n")
    return 0 if completed and profile_completed else 1


def main() -> None:
    p = argparse.ArgumentParser(description="Latency under load / over time on the real /web-call (manual).")
    p.add_argument("--mode", choices=["concurrency", "endurance", "serve-profile"], default="concurrency")
    p.add_argument("--fleet", type=int, nargs="+", default=[1, 4, 8], help="Concurrency steps.")
    p.add_argument("--minutes", type=float, default=12.0, help="Endurance call length.")
    p.add_argument(
        "--api-base-url",
        default=API_BASE_URL,
        help="Explicit client target, including the profiled server port.",
    )
    p.add_argument("--assistant-id", help="Use an already seeded assistant instead of the salon fixture helper.")
    p.add_argument("--caller-pcm", type=Path, help="Existing raw PCM16 LE, 24 kHz mono; skips paid caller synthesis.")
    p.add_argument(
        "--profile-output",
        type=Path,
        help="New JSON report file for serve-profile; never overwrites a report.",
    )
    p.add_argument(
        "--profile-seconds",
        type=float,
        default=300.0,
        help="Server observation window; 0 < seconds <= 3600.",
    )
    p.add_argument(
        "--host",
        choices=["127.0.0.1", "0.0.0.0"],
        default="127.0.0.1",
        help="Profiled server bind address.",
    )
    p.add_argument(
        "--port",
        type=int,
        default=8001,
        help="Profiled server port; does not replace the development server.",
    )
    args = p.parse_args()
    if args.mode == "serve-profile":
        if args.profile_output is None:
            p.error("serve-profile requires --profile-output")
        if not math.isfinite(args.profile_seconds) or not 0 < args.profile_seconds <= 3600 or not 0 < args.port < 65536:
            p.error("Profile duration must be finite, positive and <= 3600; port must be 1..65535")
        require_test_environment()
        config = uvicorn.Config("src.main:app", host=args.host, port=args.port, workers=1, access_log=False)
        print("Instrumenting this server PID only, with isolated test services; ordinary app logs remain independent")
        sys.exit(
            asyncio.run(
                serve_profile(uvicorn.Server(config), args.profile_output, args.profile_seconds),
                loop_factory=config.get_loop_factory(),
            )
        )
    if any(n < 1 for n in args.fleet) or not math.isfinite(args.minutes) or args.minutes <= 0:
        p.error("Fleet sizes and duration must be positive")
    if args.caller_pcm is None and not CONFIG.YANDEX_API_KEY:
        sys.exit("YANDEX_API_KEY required (assistant leg + caller clips are SpeechKit).")
    sys.exit(
        asyncio.run(
            main_async(args.mode, args.fleet, args.minutes, args.api_base_url, args.assistant_id, args.caller_pcm)
        )
    )


if __name__ == "__main__":
    main()
