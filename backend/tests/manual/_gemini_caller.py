import asyncio
import base64
import contextlib
import json
import time

import websockets

from src.config import CONFIG
from src.handlers.call_helpers.pcm_audio import pcm16_rms, resample_pcm16

from ._caller_stream import AudioBuffer
from ._conversation_spec import (
    API_BASE_URL,
    APP_SUBPROTOCOL,
    TOKEN_SUBPROTOCOL_PREFIX,
    ConvResult,
    fold_transcript_events,
)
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
    return await _bridge(auth, assistant_id, instructions, model, telephony, snr_db)


async def _bridge(
    auth,
    assistant_id: str,
    instructions: str,
    model: str,
    telephony: bool,
    snr_db: float | None,
) -> BridgeRun:
    run = BridgeRun(caller_model=model)
    rec_a = run.rec_a
    notices: list[str] = []
    tools: list[str] = []
    tool_args: dict[str, str] = {}
    caller_audio: asyncio.Queue[bytes | None] = asyncio.Queue()
    caller_text = bytearray()
    pcm = bytearray()
    assistant_audio = AudioBuffer()
    assistant_recording = bytearray()
    state = {"ended": False, "queued_audio_chunks": 0, "stream_audio_bytes": 0}
    ended = asyncio.Event()
    speaking = asyncio.Event()
    lock_a, lock_b = asyncio.Lock(), asyncio.Lock()
    children = []

    def terminate(event: dict) -> None:
        event = {
            **event,
            "at": time.monotonic(),
            "queued_audio_chunks": state["queued_audio_chunks"],
            "buffered_audio_bytes": len(pcm),
            "stream_audio_bytes": state["stream_audio_bytes"],
        }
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
                case "session.started":
                    run.events.append({**m, "at": t})
                case "audio":
                    rec_a.append((t, "audio"))
                    speaking.set()
                    audio = base64.b64decode(m["audio"])
                    run.conv.audio_bytes += len(audio)
                    run.events.append({"type": "audio", "at": t, "bytes": len(audio)})
                    assistant_audio.append(audio)
                case "stop_playback":
                    run.events.append({**m, "at": t, "discarded_audio_bytes": assistant_audio.clear()})
                case "transcript":
                    run.transcript_events.append({**m, "at": t})
                case "test_mode":
                    notices.append(m.get("message", ""))
                case "tool_call":
                    tools.append(m.get("name", ""))
                    if m.get("arguments"):
                        tool_args[m["name"]] = str(m["arguments"])
                case "call_ended":
                    terminate({"type": "server_end", "reason": m.get("reason"), "frame": m})
                    return
                case "error":
                    run.error = m.get("message") or "assistant error frame"
                    terminate({"type": "server_error", "frame": m})
                    return

    async def recv_b() -> None:
        async for raw in ws_b:
            m = json.loads(raw if isinstance(raw, str) else raw.decode())
            t = time.monotonic()
            if "usageMetadata" in m:
                run.caller_usage.append(m["usageMetadata"])
            content = m.get("serverContent") or {}
            for part in (content.get("modelTurn") or {}).get("parts", []):
                data = (part.get("inlineData") or {}).get("data")
                if data:
                    caller_audio.put_nowait(base64.b64decode(data))
                    state["queued_audio_chunks"] += 1
            transcript = (content.get("outputTranscription") or {}).get("text")
            if transcript:
                caller_text.extend(transcript.encode())
            if content.get("turnComplete"):
                caller_audio.put_nowait(None)
                if caller_text:
                    run.transcript_events.append(
                        {
                            "type": "transcript",
                            "at": t,
                            "speaker": "caller",
                            "text": caller_text.decode(errors="ignore"),
                        }
                    )
                    caller_text.clear()
            for call in (m.get("toolCall") or {}).get("functionCalls", []):
                if call.get("name") == "hang_up":
                    terminate({"type": "caller_hang_up", "call": call})
                    return

    async def caller_keepalive() -> None:
        deadline = time.monotonic()
        while not state["ended"]:
            frame = assistant_audio.frame()
            pcm16k = resample_pcm16(frame, PCM_RATE, GEMINI_IN_RATE)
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
            assistant_recording.extend(frame)
            run.audio_frames.append(
                {
                    "direction": "assistant",
                    "at": time.monotonic(),
                    "rms": round(pcm16_rms(frame), 1),
                    "pending_bytes": len(assistant_audio.pending),
                }
            )
            deadline = max(deadline + FRAME_MS / 1000, time.monotonic())
            await asyncio.sleep(max(0, deadline - time.monotonic()))

    async def silence_to_a(seconds: float) -> None:
        frame = base64.b64encode(b"\x00" * FRAME_BYTES).decode()
        for _ in range(int(seconds * 1000 / FRAME_MS)):
            await send_a({"type": "audio", "audio": frame})
            await asyncio.sleep(FRAME_MS / 1000)

    async def stream_to_a(pcm: bytes) -> None:
        state["stream_audio_bytes"] = len(pcm)
        for i in range(0, len(pcm), FRAME_BYTES):
            chunk = pcm[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\x00")
            await send_a({"type": "audio", "audio": base64.b64encode(chunk).decode()})
            state["stream_audio_bytes"] -= min(FRAME_BYTES, len(pcm) - i)
            await asyncio.sleep(FRAME_MS / 1000)

    async def drain_caller() -> None:
        turn_has_audio = False
        while not state["ended"]:
            chunk = await caller_audio.get()
            if chunk is not None:
                state["queued_audio_chunks"] -= 1
                pcm.extend(chunk)
                turn_has_audio = turn_has_audio or bool(chunk)
                if not telephony:
                    while len(pcm) >= FRAME_BYTES:
                        frame = bytes(pcm[:FRAME_BYTES])
                        del pcm[:FRAME_BYTES]
                        await stream_to_a(frame)
            elif turn_has_audio:
                tail = _telephony_degrade(bytes(pcm), snr_db) if telephony else bytes(pcm)
                pcm.clear()
                turn_has_audio = False
                await stream_to_a(tail)
                await silence_to_a(TRAILING_SILENCE_S)

    async def wait_greeting() -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(speaking.wait(), timeout=GREETING_TIMEOUT)
        await _wait_quiet(rec_a, 1.5, GREETING_TIMEOUT)
        await asyncio.sleep(1.0)

    try:
        async with (
            asyncio.timeout(GEMINI_WALL_CLOCK_S),
            websockets.connect(url_a, subprotocols=subprotocols, max_size=None) as ws_a,
            websockets.connect(url_b, max_size=None) as ws_b,
        ):
            await send_b(_setup_message(model, instructions))
            first = json.loads(await asyncio.wait_for(ws_b.recv(), timeout=15.0))
            if "setupComplete" not in first:
                run.error = "gemini setup failed"
                terminate({"type": "setup_failure", "frame": first})
                return run

            spawn(recv_a(), "assistant_receiver")
            spawn(recv_b(), "caller_receiver")
            try:
                spawn(caller_keepalive(), "caller_keepalive")
                async with asyncio.TaskGroup() as greeting_tasks:
                    greeting = greeting_tasks.create_task(wait_greeting(), name="caller_greeting")
                    terminal = greeting_tasks.create_task(ended.wait(), name="caller_greeting_end")
                    await asyncio.wait((greeting, terminal), return_when=asyncio.FIRST_COMPLETED)
                    greeting.cancel()
                    terminal.cancel()
                if not state["ended"]:
                    drain = spawn(drain_caller(), "caller_drain")
                    try:
                        await asyncio.wait_for(ended.wait(), timeout=GEMINI_WALL_CLOCK_S - 30.0)
                    except TimeoutError:
                        run.error = run.error or "caller wait timed out"
                        terminate({"type": "timeout", "reason": "caller_wait"})
                    drain.cancel()
                    await asyncio.gather(drain, return_exceptions=True)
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
                for task in children:
                    task.cancel()
                await asyncio.gather(*children, return_exceptions=True)
    except TimeoutError:
        run.error = run.error or "bridge/setup timed out"
        terminate({"type": "timeout", "reason": "bridge_or_setup"})
    except Exception as error:
        run.error = run.error or f"{type(error).__name__}: {error}"
        terminate({"type": "bridge_failure", "error": f"{type(error).__name__}: {error}"})

    run.assistant_audio_pcm = bytes(assistant_recording)
    if caller_text:
        run.events.append(
            {"type": "caller_transcript_partial", "text": caller_text.decode(errors="ignore"), "at": time.monotonic()}
        )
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
