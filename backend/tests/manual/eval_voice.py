import argparse
import asyncio
import base64
import contextlib
import json
import subprocess
import sys

import httpx2
import websockets
from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import LLMJudge

from src.config import CONFIG

from ._conversation_spec import (
    _JUDGE_MODEL,
    API_BASE_URL,
    APP_SUBPROTOCOL,
    END,
    SCENARIOS,
    TOKEN_SUBPROTOCOL_PREFIX,
    ConvResult,
    Phrases,
    SpokeAloud,
    ToolArgs,
    ToolsFired,
    _all_passed,
    _persona_next,
    _print_rates,
    _setup_assistant,
)
from ._helper import DEFAULT_EMAIL, DEFAULT_PASSWORD, check_server, get_auth_headers

# Audio plumbing — caller turns are synthesized with Yandex SpeechKit (RU-resident) and streamed
# as PCM16 24kHz, the rate the web-call session expects (mirrors check_web_call.py).
TTS_URL = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
CALLER_VOICE = "filipp"  # distinct from the salon agent's voice so STT doesn't conflate speakers
CALLER_SPEED = 1.0
PCM_RATE = 24000
FRAME_MS = 40
FRAME_BYTES = int(PCM_RATE * 2 * FRAME_MS / 1000)
MAX_TURNS = 6  # bound call length (audio is real-time)
GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
TOOL_GRACE = 8.0  # post-tool round-trip (search → result → spoken answer); mirrors check_web_call
TURN_GRACE = 2.0
END_LINGER_S = 12.0  # after the caller's goodbye, the agent confirms then end_calls on silence — wait for it
VAD_CLOSE_SILENCE_S = 1.2  # trailing silence that lets the server VAD mark end-of-speech


def synth_at_speed(text: str, speed: float) -> bytes:
    resp = httpx2.post(
        TTS_URL,
        headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
        data={
            "text": text,
            "lang": "ru-RU",
            "voice": CALLER_VOICE,
            "speed": str(speed),
            "format": "lpcm",
            "sampleRateHertz": "48000",
            "folderId": CONFIG.YANDEX_FOLDER_ID,
        },
        timeout=30,
    )
    resp.raise_for_status()
    return resp.content


def _synth(text: str) -> bytes:
    return synth_at_speed(text, CALLER_SPEED)


def _to_pcm24(lpcm48k: bytes) -> bytes:
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le", "-ar", "48000", "-ac", "1",
           "-i", "-", "-f", "s16le", "-ar", str(PCM_RATE), "-ac", "1", "-"]  # fmt: skip
    proc = subprocess.run(cmd, input=lpcm48k, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg: {proc.stderr.decode(errors='ignore')[:200]}")
    return proc.stdout


def trailing_silence_seconds(pcm: bytes) -> float:
    for i in range(len(pcm) - FRAME_BYTES, -1, -FRAME_BYTES):
        block = pcm[i : i + FRAME_BYTES]
        peak = max(
            (abs(int.from_bytes(block[j : j + 2], "little", signed=True)) for j in range(0, len(block) - 1, 2)),
            default=0,
        )
        if peak > 500:
            return (len(pcm) - i - FRAME_BYTES) / FRAME_BYTES * FRAME_MS / 1000
    return 0.0


async def _send_pcm(ws, pcm: bytes) -> None:
    for i in range(0, len(pcm), FRAME_BYTES):
        await ws.send(json.dumps({"type": "audio", "audio": base64.b64encode(pcm[i : i + FRAME_BYTES]).decode()}))
        await asyncio.sleep(FRAME_MS / 1000)


async def _send_silence(ws, seconds: float) -> None:
    frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(int(seconds * 1000 / FRAME_MS)):
        await ws.send(json.dumps({"type": "audio", "audio": frame}))
        await asyncio.sleep(FRAME_MS / 1000)


async def _stream_audio(ws, pcm: bytes) -> None:
    await _send_pcm(ws, pcm)
    await _send_silence(ws, VAD_CLOSE_SILENCE_S)


async def _linger_silence(ws, state: dict, seconds: float) -> None:
    # Hold the line open with silence so a silence-triggered end_call lands (web-call has no idle fallback).
    silence = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
    for _ in range(int(seconds * 1000 / FRAME_MS)):
        if state["ended"]:
            return
        with contextlib.suppress(Exception):
            await ws.send(json.dumps({"type": "audio", "audio": silence}))
        await asyncio.sleep(FRAME_MS / 1000)


async def _run_conversation_audio(token: str, assistant_id: str, persona: str) -> ConvResult:
    ws_url = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    transcript: list[dict] = []
    tools: list[str] = []
    tool_args: dict[str, str] = {}
    state = {"ended": False, "error": None, "audio_bytes": 0}
    new_assistant = asyncio.Event()

    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:

        async def receiver() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                match msg.get("type"):
                    case "audio":
                        # Transcripts alone can't tell a working call from a silent one: a run with perfect text and
                        # zero TTS bytes is the worst bug a voice product has, and it would score 100% green.
                        state["audio_bytes"] += len(base64.b64decode(msg.get("audio", "")))
                    case "transcript":
                        # Only the assistant's turns feed the persona + scoring; we already know what
                        # the caller "said" (we synthesized it), so the server's user-STT is skipped.
                        if msg.get("speaker") == "assistant":
                            transcript.append({"role": "assistant", "text": msg.get("text", "")})
                            new_assistant.set()
                    case "tool_call":
                        name = msg.get("name", "")
                        tools.append(name)
                        if msg.get("arguments"):
                            tool_args[name] = str(msg["arguments"])
                        if name == "end_call":
                            state["ended"] = True
                    case "call_ended":
                        # A model end_call surfaces here as reason="assistant_request" (web_call.py:320),
                        # NOT as a tool_call event — map it back so the end_call assertion can see it.
                        if msg.get("reason") == "assistant_request":
                            tools.append("end_call")
                        state["ended"] = True
                        return
                    case "error":
                        state["error"] = msg.get("message")
                        state["ended"] = True
                        return

        recv = asyncio.create_task(receiver())
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(new_assistant.wait(), timeout=GREETING_TIMEOUT)  # greeting
            print(f"  [greeting received: {bool(transcript)}]", file=sys.stderr)
            await asyncio.sleep(2.0)  # let VAD enable after the greeting plays

            for _turn in range(MAX_TURNS):
                if state["ended"]:
                    break
                raw_line = await _persona_next(persona, transcript)
                closing = END in raw_line
                line = raw_line.replace(END, "").strip()
                if not line:
                    break
                transcript.append({"role": "user", "text": line})
                tools_before = len(tools)
                new_assistant.clear()
                pcm = _to_pcm24(_synth(line))
                await _stream_audio(ws, pcm)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(new_assistant.wait(), timeout=RESPONSE_TIMEOUT)
                await asyncio.sleep(TOOL_GRACE if len(tools) > tools_before else TURN_GRACE)
                if state["ended"]:
                    break
                if closing:
                    # Caller said goodbye; the agent confirms then end_calls on the ensuing silence — wait for it.
                    await _linger_silence(ws, state, END_LINGER_S)
                    break

            with contextlib.suppress(Exception):
                await ws.send(json.dumps({"type": "end"}))
            await asyncio.sleep(0.3)
        except websockets.ConnectionClosed:
            print(
                f"  [ws closed early: turns={sum(1 for m in transcript if m['role'] == 'user')} err={state['error']}]",
                file=sys.stderr,
            )
        finally:
            recv.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv

    # Assistant turns drive must_say / judge; "(caller)" lines are our intended text (pre-STT).
    assistant_text = " ".join(m["text"] for m in transcript if m["role"] == "assistant")
    dialogue = "\n".join(f"{m['role']}: {m['text']}" for m in transcript)
    return ConvResult(
        dialogue=dialogue,
        assistant_text=assistant_text,
        tools=tools,
        tool_args=tool_args,
        audio_bytes=state["audio_bytes"],
    )


def _make_task(base_url: str, auth: dict):
    token = auth["Authorization"].removeprefix("Bearer ")

    async def run(scenario) -> ConvResult:
        assistant_id = await _setup_assistant(base_url, auth, scenario)
        result = await _run_conversation_audio(token, assistant_id, scenario.persona)
        print(f"\n── {scenario.name} (VOICE) ──")
        for ln in result.dialogue.split("\n"):
            print(f"  {ln}")
        print(f"  tools: {result.tools or 'none'}")
        return result

    return run


def _build_dataset(only: list[str]) -> Dataset:
    cases = []
    for s in SCENARIOS:
        if only and s.name not in only:
            continue
        evaluators = (LLMJudge(rubric=s.expect.goal, model=_JUDGE_MODEL),) if s.expect.goal else ()
        cases.append(Case(name=s.name, inputs=s, metadata=s.expect, evaluators=evaluators))
    return Dataset(name="alloya-voice", cases=cases, evaluators=[ToolsFired(), Phrases(), ToolArgs(), SpokeAloud()])


async def main_async(only: list[str], repeat: int) -> int:
    check_server(API_BASE_URL)
    auth = get_auth_headers(API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    dataset = _build_dataset(only)
    if not dataset.cases:
        print(f"No scenarios match {only}. Available: {[s.name for s in SCENARIOS]}")
        return 2
    # max_concurrency=1: the realtime model is stateful per-call and audio is real-time — don't overlap calls.
    report = await dataset.evaluate(_make_task(API_BASE_URL, auth), max_concurrency=1, repeat=repeat)
    print()
    report.print(include_input=False, include_output=False, include_durations=True, include_reasons=True)
    _print_rates(report)
    print(
        "\nNote: voice mode spells digits ('тысяча пятьсот'), so digit must_say/_not_say may misfire — the judge is authoritative."
    )
    return 0 if _all_passed(report) else 1


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Audio web-call behavioral eval (persona → TTS → realtime voice → judge)."
    )
    parser.add_argument("--only", nargs="+", default=[], help="Run only these scenario names.")
    parser.add_argument("--repeat", type=int, default=1, help="Run each scenario N times (audio is non-deterministic).")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args.only, args.repeat)))


if __name__ == "__main__":
    main()
