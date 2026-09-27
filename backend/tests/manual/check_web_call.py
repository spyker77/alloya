import argparse
import asyncio
import subprocess
import sys
import time
from pathlib import Path

from src.config import CONFIG

from ._helper import (
    API_BASE_URL,
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    check_server,
    get_auth_headers,
    get_or_create_assistant_by_name,
)
from ._web_call import (
    GREETING_TIMEOUT,
    PCM_RATE,
    TOOL_GRACE,
    VAD_SETTLE_S,
    bearer_token,
    fold_transcript_events,
    web_call,
)

ASSISTANT_NAME = "Web Call Test"
DEFAULT_AUDIO = str(Path(__file__).resolve().parents[1] / "test-audio.mp3")

ASSISTANT_CONFIG = {
    "description": "Headless web-call pipeline validation (STT→LLM→TTS).",
    "system_prompt": (
        "Ты — дружелюбный голосовой ассистент для проверки связи. "
        "Поздоровайся и ответь на реплику собеседника одним коротким предложением."
    ),
    "first_message": "Здравствуйте! Это тестовый звонок. Вы меня слышите?",
    "first_message_mode": "assistant-speaks-first",
    "enabled_builtin_tools": [],
    "recording_enabled": False,
}


def decode_to_pcm16_24k(path: str, max_seconds: float) -> bytes:
    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-t", str(max_seconds),
        "-i", path, "-f", "s16le", "-acodec", "pcm_s16le",
        "-ac", "1", "-ar", str(PCM_RATE), "-",
    ]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode(errors='ignore')[:300]}")
    return proc.stdout


def _ms(value: float | None) -> str:
    return f"{value * 1000:.0f} ms" if value is not None else "(n/a)"


def silent_lines(events: list[dict]) -> list[str]:
    silent, watermark, heard = [], 0, 0
    for event in fold_transcript_events(events):
        if event["type"] == "audio":
            heard += event["bytes"]
        elif event["type"] == "transcript" and event.get("speaker") == "assistant" and event.get("text", "").strip():
            if heard <= watermark:
                silent.append(event["text"])
            watermark = heard
    return silent


async def run_session(token: str, assistant_id: str, pcm: bytes | None, require_stt: bool, base_url: str) -> bool:
    response_s = None
    async with web_call(token, assistant_id, base_url) as call:
        greeted = await call.wait_until(lambda c: bool(c.assistant_transcripts()), GREETING_TIMEOUT)
        if not greeted:
            print("  ✗ no assistant greeting within timeout")
        if pcm and greeted:
            await asyncio.sleep(VAD_SETTLE_S)
            print(f"  streaming {len(pcm)} bytes of input audio...")
            sent_at = await call.speak(pcm)
            if await call.wait_reply(sent_at):
                response_s = call.assistant_transcripts(sent_at)[0]["at"] - sent_at
            if call.tool_names():
                await asyncio.sleep(TOOL_GRACE)
        await call.end()

    for event in call.events:
        match event["type"]:
            case "session.started":
                print(f"  session.started: {event.get('session_id')}")
            case "transcript":
                print(f"  [{event.get('speaker')}] {event.get('text', '')}")
            case "tool_call":
                print(f"  tool_call: {event.get('name')} — {event.get('message', '')}")
            case "user_speaking" if event.get("speaking"):
                print("  user_speaking: true (VAD detected the caller)")
            case "call_ended":
                print(f"  call_ended: {event.get('reason')}")
            case "error":
                print(f"  ERROR: {event.get('message')}")

    session = next((e.get("session_id") for e in call.events if e["type"] == "session.started"), None)
    assistant = call.assistant_transcripts()
    greeting = assistant[0] if assistant else None
    user_lines = [e.get("text", "") for e in call.of_type("transcript") if e.get("speaker") == "user"]
    response = assistant[-1].get("text", "") if len(assistant) > 1 else None
    first_audio = call.first_audio_after(0.0)
    silent = silent_lines(call.events)

    print("\n── Summary ──────────────────────────────────────")
    print(f"  session            : {session}")
    print(f"  greeting (LLM→TTS) : {greeting.get('text') if greeting else '(none)'}")
    print(f"  assistant audio    : {call.audio_bytes} bytes")
    print(f"  user transcript    : {user_lines[-1] if user_lines else '(none)'}")
    print(f"  response after STT : {response or '(none)'}")
    print(f"  tool calls         : {', '.join(call.tool_names()) or '(none)'}")
    print(f"  call_ended reason  : {call.ended_frame.get('reason') if call.ended_frame else '(none)'}")
    print(f"  ttf transcript     : {_ms(greeting['at'] - call.started if greeting else None)}  (connect→greeting)")
    print(f"  ttf audio          : {_ms(first_audio - call.started if first_audio else None)}  (connect→first audio)")
    overlapped = response_s is not None and response_s < 0.05
    stt = "(overlapped mid-stream — use a short --audio clip)" if overlapped else _ms(response_s)
    print(f"  stt reply latency  : {stt}  (audio sent→response)")
    if silent:
        print("  ✗ FIDELITY: assistant transcript shown but NEVER spoken (no audio):")
        for text in silent:
            print(f"      · {text!r}")

    if call.error or silent:
        return False
    ok = bool(greeting) and call.audio_bytes > 0
    if require_stt:
        ok = ok and bool(user_lines) and bool(response)
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description="Headless web-call probe (STT→LLM→TTS realtime pipeline).")
    parser.add_argument("--model", default=CONFIG.REALTIME_MODEL, help="Realtime model id from the registry.")
    parser.add_argument("--voice", default="sofia")
    parser.add_argument("--system-prompt", help="Override the assistant system prompt (e.g. to probe tool calling).")
    parser.add_argument("--first-message", help="Override the assistant first message.")
    parser.add_argument("--audio", default=DEFAULT_AUDIO, help="Audio file for the STT leg; 'none' to skip.")
    parser.add_argument("--max-audio-seconds", type=float, default=15.0)
    parser.add_argument(
        "--require-stt", action="store_true", help="Fail unless STT transcript + response are received."
    )
    parser.add_argument("--base-url", default=API_BASE_URL)
    parser.add_argument("--email", default=DEFAULT_EMAIL)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    args = parser.parse_args()

    check_server(args.base_url)
    auth = get_auth_headers(args.base_url, args.email, args.password)

    config = dict(ASSISTANT_CONFIG, voice=args.voice)
    if args.system_prompt:
        config["system_prompt"] = args.system_prompt
    if args.first_message:
        config["first_message"] = args.first_message
    assistant_id = get_or_create_assistant_by_name(args.base_url, auth, ASSISTANT_NAME, config)

    pcm = None
    if args.audio and args.audio.lower() != "none":
        if not Path(args.audio).exists():
            print(f"⚠️  audio not found: {args.audio} — running greeting-only")
        else:
            pcm = decode_to_pcm16_24k(args.audio, args.max_audio_seconds)

    print(
        f"\nConnecting {args.base_url} assistant={assistant_id}\n  model={args.model} voice={args.voice} stt={'on' if pcm else 'off'}\n"
    )

    t0 = time.time()
    ok = asyncio.run(run_session(bearer_token(auth), assistant_id, pcm, args.require_stt, args.base_url))
    print(f"\n{'✅ PASS' if ok else '❌ FAIL'} — pipeline {'validated' if ok else 'failed'} in {time.time() - t0:.1f}s")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
