import argparse
import asyncio
import base64
import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import websockets

from ._helper import (
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    check_server,
    get_auth_headers,
    get_or_create_assistant_by_name,
)

# Mirrors src/security/auth.py — the WebSocket auth handshake.
TOKEN_SUBPROTOCOL_PREFIX = "access_token."
APP_SUBPROTOCOL = "alloya.v1"

API_BASE_URL = "http://localhost:8000"
ASSISTANT_NAME = "Web Call Test"
DEFAULT_AUDIO = str(Path(__file__).resolve().parents[1] / "test-audio.mp3")

PCM_RATE = 24000  # realtime session input rate (PCM16 mono)
FRAME_MS = 40
FRAME_BYTES = int(PCM_RATE * 2 * FRAME_MS / 1000)
GREETING_TIMEOUT = 30.0
RESPONSE_TIMEOUT = 30.0
CLOSE_TIMEOUT = 25.0

ASSISTANT_CONFIG = {
    "description": "Headless web-call pipeline validation (STT→LLM→TTS).",
    "system_prompt": (
        "Ты — дружелюбный голосовой ассистент для проверки связи. "
        "Поздоровайся и ответь на реплику собеседника одним коротким предложением."
    ),
    "language": "ru",
    "vad_mode": "medium",
    "silence_timeout_seconds": 15,
    "max_duration_seconds": 60,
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


def attach_knowledge(base_url: str, auth: dict, assistant_id: str, path: str) -> None:
    fname = Path(path).name
    with Path(path).open("rb") as f:
        resp = httpx.post(
            f"{base_url}/api/knowledge", headers=auth, files={"file": (fname, f, "text/markdown")}, timeout=30
        )
    resp.raise_for_status()
    doc_id = resp.json()["id"]
    print(f"  uploaded {fname} ({doc_id}); waiting for indexing...")
    deadline = time.time() + 120
    while time.time() < deadline:
        items = httpx.get(f"{base_url}/api/knowledge?page_size=100", headers=auth, timeout=15).json().get("items", [])
        doc = next((d for d in items if d["id"] == doc_id), None)
        status = doc.get("status") if doc else None
        if status == "ready":
            print("  indexed (ready)")
            break
        if status == "failed":
            raise RuntimeError(f"indexing failed: {doc.get('error_message')}")
        time.sleep(3)
    else:
        raise RuntimeError("document not ready within timeout")
    r = httpx.patch(
        f"{base_url}/api/assistants/{assistant_id}", headers=auth, json={"knowledge_document_ids": [doc_id]}, timeout=15
    )
    r.raise_for_status()
    print("  linked document to assistant")


async def _stream_audio(ws, pcm: bytes) -> None:
    with contextlib.suppress(websockets.exceptions.ConnectionClosed):
        for i in range(0, len(pcm), FRAME_BYTES):
            frame = pcm[i : i + FRAME_BYTES]
            await ws.send(json.dumps({"type": "audio", "audio": base64.b64encode(frame).decode()}))
            await asyncio.sleep(FRAME_MS / 1000)
        # Trailing ~1s of silence so server VAD detects end-of-speech and replies.
        silence = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
        for _ in range(int(1000 / FRAME_MS)):
            await ws.send(json.dumps({"type": "audio", "audio": silence}))
            await asyncio.sleep(FRAME_MS / 1000)


async def run_session(
    ws_url: str,
    token: str,
    pcm: bytes | None,
    require_stt: bool,
    expect_close: bool = False,
    expect_barge_in: bool = False,
) -> bool:
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    result = {
        "session_id": None, "greeting": None, "user_tx": None, "response": None,
        "audio_bytes": 0, "error": None, "tools": [], "call_ended": None,
        "greeting_ms": None, "first_audio_ms": None, "response_ms": None, "user_speaking": 0,
        "assistant_lines": [],
    }  # fmt: skip
    greeting_done = asyncio.Event()
    response_after_audio = asyncio.Event()

    async with websockets.connect(ws_url, subprotocols=subprotocols, max_size=None) as ws:
        connect_at = time.monotonic()

        async def receiver() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                match msg.get("type"):
                    case "session.started":
                        result["session_id"] = msg.get("session_id")
                        print(f"  session.started: {result['session_id']}")
                    case "audio":
                        if result["first_audio_ms"] is None:
                            result["first_audio_ms"] = (time.monotonic() - connect_at) * 1000
                        result["audio_bytes"] += len(base64.b64decode(msg.get("audio", "")))
                    case "transcript":
                        speaker, text = msg.get("speaker"), msg.get("text", "")
                        print(f"  [{speaker}] {text}")
                        if speaker == "assistant":
                            # (line text, audio bytes so far) — for the shown==spoken fidelity check below.
                            result["assistant_lines"].append((text, result["audio_bytes"]))
                            if result["greeting"] is None:
                                result["greeting"] = text
                                result["greeting_ms"] = (time.monotonic() - connect_at) * 1000
                                greeting_done.set()
                            else:
                                result["response"] = text
                                response_after_audio.set()
                        elif speaker == "user":
                            result["user_tx"] = text
                    case "tool_call":
                        result["tools"].append(msg.get("name"))
                        print(f"  tool_call: {msg.get('name')} — {msg.get('message', '')}")
                    case "user_speaking":
                        if msg.get("speaking"):
                            result["user_speaking"] += 1
                            print("  user_speaking: true (VAD detected the caller)")
                    case "call_ended":
                        result["call_ended"] = msg.get("reason")
                        print(f"  call_ended: {msg.get('reason')}")
                        return
                    case "error":
                        result["error"] = msg.get("message")
                        print(f"  ERROR: {result['error']}")
                        return

        recv_task = asyncio.create_task(receiver())
        try:
            try:
                await asyncio.wait_for(greeting_done.wait(), timeout=GREETING_TIMEOUT)
            except TimeoutError:
                print("  ✗ no assistant greeting within timeout")

            if pcm and result["greeting"]:
                await asyncio.sleep(2.0)  # let VAD enable after the greeting
                print(f"  streaming {len(pcm)} bytes of input audio...")
                response_after_audio.clear()  # measure the reply to end-of-input, not a mid-stream turn
                await _stream_audio(ws, pcm)
                if expect_barge_in:
                    # Let the assistant get mid-reply, then stream a second utterance OVER it — the barge-in.
                    await asyncio.sleep(2.0)
                    print("  ⚡ barging in (streaming a second utterance over the reply)...")
                    await _stream_audio(ws, pcm)
                    await asyncio.sleep(3.0)  # observe the barge-in handling
                elif not expect_close:  # expect_close waits for the server to close, not for a reply transcript
                    audio_sent_at = time.monotonic()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(response_after_audio.wait(), timeout=RESPONSE_TIMEOUT)
                        result["response_ms"] = (time.monotonic() - audio_sent_at) * 1000
                    # Grace for a tool round-trip (search → result → spoken answer) to land;
                    # result["response"] keeps the latest assistant transcript.
                    if result["tools"]:
                        await asyncio.sleep(8.0)

            if expect_close:
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(recv_task), timeout=CLOSE_TIMEOUT)
            else:
                with contextlib.suppress(Exception):
                    await ws.send(json.dumps({"type": "end"}))
                await asyncio.sleep(0.3)
        finally:
            recv_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv_task

    def _ms(v: float | None) -> str:
        return f"{v:.0f} ms" if v is not None else "(n/a)"

    print("\n── Summary ──────────────────────────────────────")
    print(f"  session            : {result['session_id']}")
    print(f"  greeting (LLM→TTS) : {result['greeting'] or '(none)'}")
    print(f"  assistant audio    : {result['audio_bytes']} bytes")
    print(f"  user transcript    : {result['user_tx'] or '(none)'}")
    print(f"  response after STT : {result['response'] or '(none)'}")
    print(f"  tool calls         : {', '.join(result['tools']) or '(none)'}")
    print(f"  call_ended reason  : {result['call_ended'] or '(none)'}")
    print(f"  ttf transcript     : {_ms(result['greeting_ms'])}  (connect→greeting)")
    print(f"  ttf audio          : {_ms(result['first_audio_ms'])}  (connect→first audio)")
    stt_lat = result["response_ms"]
    stt_str = (
        "(overlapped mid-stream — use a short --audio clip)" if stt_lat is not None and stt_lat < 50 else _ms(stt_lat)
    )
    print(f"  stt reply latency  : {stt_str}  (audio sent→response)")

    # Fidelity: an assistant line with no new audio since the previous one was shown but never spoken.
    silent_lines, watermark = [], 0
    for line_text, line_watermark in result["assistant_lines"]:
        if line_watermark <= watermark:
            silent_lines.append(line_text)
        watermark = line_watermark
    if silent_lines:
        print("  ✗ FIDELITY: assistant transcript shown but NEVER spoken (no audio):")
        for t in silent_lines:
            print(f"      · {t!r}")

    if result["error"]:
        return False
    if silent_lines:
        return False
    if expect_barge_in:
        # ≥2 means VAD registered both the first utterance and the interrupt streamed over the reply.
        print(f"  user_speaking events: {result['user_speaking']} (need ≥2: reply + interrupt)")
        if result["user_speaking"] >= 2:
            print("  ✓ the interrupt was registered while the assistant replied (barge-in detected)")
            return True
        print("  ✗ interrupt not registered — barge-in not working, or the reply was too short to interrupt")
        return False
    if expect_close:
        reason = result["call_ended"]
        if reason == "assistant_request":  # the control-plane close path (web_call _cp_apply_end); NOT idle/timeout
            print(f"  ✓ control plane closed the call (reason={reason})")
            return True
        if reason:
            print(f"  ✗ call ended via '{reason}', NOT the control plane — END on response.done did not fire")
        else:
            print("  ✗ call NOT closed — control plane did not end it (would hang to silence-timeout)")
        return False
    ok = bool(result["greeting"]) and result["audio_bytes"] > 0
    if require_stt:
        ok = ok and bool(result["user_tx"]) and bool(result["response"])
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description="Headless web-call probe (STT→LLM→TTS realtime pipeline).")
    parser.add_argument("--model", default="speech-realtime-260528", help="Realtime model id from the registry.")
    parser.add_argument("--voice", default="marina")
    parser.add_argument("--system-prompt", help="Override the assistant system prompt (e.g. to probe tool calling).")
    parser.add_argument("--first-message", help="Override the assistant first message.")
    parser.add_argument(
        "--probe-tools", action="store_true", help="Force an immediate end_call to verify tool calling."
    )
    parser.add_argument("--knowledge-file", help="Upload + link a KB doc to the assistant (validates file_search).")
    parser.add_argument("--audio", default=DEFAULT_AUDIO, help="Audio file for the STT leg; 'none' to skip.")
    parser.add_argument("--max-audio-seconds", type=float, default=15.0)
    parser.add_argument(
        "--require-stt", action="store_true", help="Fail unless STT transcript + response are received."
    )
    parser.add_argument(
        "--expect-close",
        action="store_true",
        help="Assert the control plane ends the call after a caller goodbye. Pair with --audio of a goodbye clip "
        "(e.g. «на этом всё, до свидания»); a timeout means END-on-response.done did not fire.",
    )
    parser.add_argument(
        "--barge-in",
        action="store_true",
        help="Stream a second utterance OVER the assistant's reply and assert the interrupt is registered. "
        "Timing-sensitive spot-check (the deterministic net is test_realtime_replay.py).",
    )
    parser.add_argument("--base-url", default=API_BASE_URL)
    parser.add_argument("--email", default=DEFAULT_EMAIL)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    args = parser.parse_args()

    check_server(args.base_url)
    auth = get_auth_headers(args.base_url, args.email, args.password)
    token = auth["Authorization"].removeprefix("Bearer ")

    config = dict(ASSISTANT_CONFIG, llm_model=args.model, voice=args.voice)
    if args.probe_tools:
        config["system_prompt"] = (
            "Поздоровайся одним словом, затем СРАЗУ вызови инструмент end_call, чтобы завершить звонок. "
            "Не жди ответа собеседника."
        )
    if args.barge_in:  # reply at length so there's something to interrupt mid-stream
        config["system_prompt"] = "Ты — голосовой ассистент. Отвечай развёрнуто, в несколько предложений."
    if args.system_prompt:
        config["system_prompt"] = args.system_prompt
    if args.first_message:
        config["first_message"] = args.first_message
    assistant_id = get_or_create_assistant_by_name(args.base_url, auth, ASSISTANT_NAME, config)

    if args.knowledge_file:
        attach_knowledge(args.base_url, auth, assistant_id, args.knowledge_file)

    pcm = None
    if args.audio and args.audio.lower() != "none":
        if not Path(args.audio).exists():
            print(f"⚠️  audio not found: {args.audio} — running greeting-only")
        else:
            pcm = decode_to_pcm16_24k(args.audio, args.max_audio_seconds)

    ws_url = f"{args.base_url.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    print(f"\nConnecting {ws_url}\n  model={args.model} voice={args.voice} stt={'on' if pcm else 'off'}\n")

    if args.expect_close and pcm is None:
        print("⚠️  --expect-close needs a goodbye --audio clip to trigger the control-plane END.")
    if args.barge_in and pcm is None:
        print("⚠️  --barge-in needs an --audio clip (it's streamed twice: the utterance + the interrupt).")

    t0 = time.time()
    ok = asyncio.run(
        run_session(
            ws_url,
            token,
            pcm,
            args.require_stt,
            expect_close=args.expect_close,
            expect_barge_in=args.barge_in,
        )
    )
    print(f"\n{'✅ PASS' if ok else '❌ FAIL'} — pipeline {'validated' if ok else 'failed'} in {time.time() - t0:.1f}s")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
