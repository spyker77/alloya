import asyncio
import base64
import contextlib
import json
import time

import websockets

from src.config import CONFIG

from ._conversation_spec import API_BASE_URL, APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX, ConvResult
from .probe_realtime_caller import (
    FRAME_BYTES,
    FRAME_MS,
    GREETING_TIMEOUT,
    PCM_RATE,
    TRAILING_SILENCE_S,
    BridgeRun,
    _telephony_degrade,
    _wait_quiet,
)
from .smart_turn.audio import _ffmpeg

GEMINI_CALLER_MODEL = "gemini-3.1-flash-live-preview"
GEMINI_WS_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
GEMINI_IN_RATE = 16000
GEMINI_WALL_CLOCK_S = 240.0


def _setup_message(model: str, instructions: str) -> dict:
    return {
        "setup": {
            "model": f"models/{model}",
            "generationConfig": {"responseModalities": ["AUDIO"]},
            "systemInstruction": {"parts": [{"text": instructions}]},
            "outputAudioTranscription": {},
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": "hang_up",
                            "description": "Вызови, когда разговор завершён: ты попрощался и цель звонка достигнута.",
                        }
                    ]
                }
            ],
        }
    }


async def gemini_bridge_run(
    auth,
    assistant_id: str,
    instructions: str,
    model: str,
    telephony: bool,
    snr_db: float | None,
) -> BridgeRun:
    return await asyncio.wait_for(
        _bridge(auth, assistant_id, instructions, model, telephony, snr_db), timeout=GEMINI_WALL_CLOCK_S
    )


async def _bridge(
    auth,
    assistant_id: str,
    instructions: str,
    model: str,
    telephony: bool,
    snr_db: float | None,
) -> BridgeRun:
    run = BridgeRun()
    rec_a = run.rec_a
    lines: list[tuple[float, str, str]] = []
    notices: list[str] = []
    tools: list[str] = []
    tool_args: dict[str, str] = {}
    caller_pcm = bytearray()
    caller_text = bytearray()
    state = {"ended": False, "last_a_audio": 0.0, "turn_done": False}
    ended = asyncio.Event()
    speaking = asyncio.Event()
    lock_a, lock_b = asyncio.Lock(), asyncio.Lock()

    url_a = f"{API_BASE_URL.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"
    token = auth["Authorization"].removeprefix("Bearer ")
    subprotocols = [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]
    url_b = f"{GEMINI_WS_URL}?key={CONFIG.GOOGLE_API_KEY}"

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
                    rec_a.append((t, "audio"))
                    speaking.set()
                    state["last_a_audio"] = t
                    pcm16k = _ffmpeg(base64.b64decode(m["audio"]), PCM_RATE, GEMINI_IN_RATE)
                    await send_b(
                        {
                            "realtimeInput": {
                                "audio": {
                                    "data": base64.b64encode(pcm16k).decode(),
                                    "mimeType": f"audio/pcm;rate={GEMINI_IN_RATE}",
                                }
                            }
                        }
                    )
                case "transcript":
                    if m.get("speaker") == "assistant":
                        lines.append((t, "assistant", m.get("text", "")))
                case "test_mode":
                    notices.append(m.get("message", ""))
                case "tool_call":
                    tools.append(m.get("name", ""))
                    if m.get("arguments"):
                        tool_args[m["name"]] = str(m["arguments"])
                case "call_ended":
                    state["ended"] = True
                    ended.set()
                    return
                case "error":
                    run.error = m.get("message")
                    ended.set()
                    return

    async def recv_b() -> None:
        async for raw in ws_b:
            m = json.loads(raw if isinstance(raw, str) else raw.decode())
            t = time.monotonic()
            content = m.get("serverContent") or {}
            for part in (content.get("modelTurn") or {}).get("parts", []):
                data = (part.get("inlineData") or {}).get("data")
                if data:
                    caller_pcm.extend(base64.b64decode(data))
            transcript = (content.get("outputTranscription") or {}).get("text")
            if transcript:
                caller_text.extend(transcript.encode())
            if content.get("turnComplete"):
                state["turn_done"] = True
                if caller_text:
                    lines.append((t, "caller", caller_text.decode(errors="ignore")))
                    caller_text.clear()
            for call in (m.get("toolCall") or {}).get("functionCalls", []):
                if call.get("name") == "hang_up":
                    state["ended"] = True
                    ended.set()
                    return

    async def caller_keepalive() -> None:
        # Same trick as the OpenAI leg: hold the caller's input line open with silence whenever the assistant is
        # quiet, so Gemini's automatic VAD sees end-of-turn instead of a stalled stream.
        frame_16k = base64.b64encode(b"\x00" * int(GEMINI_IN_RATE * 2 * FRAME_MS / 1000)).decode()
        while not state["ended"]:
            await asyncio.sleep(FRAME_MS / 1000)
            if time.monotonic() - state["last_a_audio"] > 0.2:
                await send_b(
                    {"realtimeInput": {"audio": {"data": frame_16k, "mimeType": f"audio/pcm;rate={GEMINI_IN_RATE}"}}}
                )

    async def silence_to_a(seconds: float) -> None:
        frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
        for _ in range(int(seconds * 1000 / FRAME_MS)):
            await send_a({"type": "audio", "audio": frame})
            await asyncio.sleep(FRAME_MS / 1000)

    async def stream_to_a(pcm: bytes) -> None:
        for i in range(0, len(pcm), FRAME_BYTES):
            chunk = pcm[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\x00")
            await send_a({"type": "audio", "audio": base64.b64encode(chunk).decode()})
            await asyncio.sleep(FRAME_MS / 1000)

    async def drain_caller() -> None:
        # Stream each Gemini turn to the assistant at real-time pace, then trailing silence for Yandex server-VAD.
        # Under --telephony the whole turn is buffered first so the 8k band-limit runs once per turn.
        while not state["ended"]:
            while not caller_pcm and not state["ended"]:
                await asyncio.sleep(0.02)
            if state["ended"]:
                return
            if telephony:
                while not state["turn_done"] and not state["ended"]:
                    await asyncio.sleep(0.05)
                state["turn_done"] = False
                await stream_to_a(_telephony_degrade(bytes(caller_pcm), snr_db))
                caller_pcm.clear()
            else:
                state["turn_done"] = False
                while not state["ended"]:
                    await asyncio.sleep(FRAME_MS / 1000)
                    if len(caller_pcm) >= FRAME_BYTES:
                        frame = bytes(caller_pcm[:FRAME_BYTES])
                        del caller_pcm[:FRAME_BYTES]
                        await send_a({"type": "audio", "audio": base64.b64encode(frame).decode()})
                    elif state["turn_done"]:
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

    async with (
        websockets.connect(url_a, subprotocols=subprotocols, max_size=None) as ws_a,
        websockets.connect(url_b, max_size=None) as ws_b,
    ):
        await send_b(_setup_message(model, instructions))
        first = json.loads(await asyncio.wait_for(ws_b.recv(), timeout=15.0))
        if "setupComplete" not in first:
            run.error = f"gemini setup failed: {first}"
            return run

        ta, tb = asyncio.create_task(recv_a()), asyncio.create_task(recv_b())
        tk = None
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(speaking.wait(), timeout=GREETING_TIMEOUT)
            await _wait_quiet(rec_a, 1.5, GREETING_TIMEOUT)
            await asyncio.sleep(1.0)
            tk = asyncio.create_task(caller_keepalive())
            drain = asyncio.create_task(drain_caller())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ended.wait(), timeout=GEMINI_WALL_CLOCK_S - 30.0)
            drain.cancel()
            await asyncio.gather(drain, return_exceptions=True)
            with contextlib.suppress(Exception):
                await send_a({"type": "end"})
            await asyncio.sleep(0.3)
        finally:
            children = [t for t in (ta, tb, tk) if t]
            for task in children:
                task.cancel()
            await asyncio.gather(*children, return_exceptions=True)

    dialogue = "\n".join(f"{role}: {text}" for _, role, text in sorted(lines) if text)
    assistant_text = " ".join(text for _, role, text in lines if role == "assistant")
    run.conv = ConvResult(
        dialogue=dialogue,
        assistant_text=assistant_text,
        tools=tools,
        tool_args=tool_args,
        notices=notices,
    )
    return run
