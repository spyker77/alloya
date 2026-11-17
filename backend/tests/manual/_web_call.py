import asyncio
import base64
import contextlib
import json
import subprocess
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx2
import websockets

from src.config import CONFIG
from src.handlers.web_call import WebCallHandler
from src.security.auth import APP_SUBPROTOCOL, TOKEN_SUBPROTOCOL_PREFIX

from ._caller_stream import AudioBuffer
from ._helper import API_BASE_URL

TTS_URL = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
TTS_RATE = 48000
TTS_TIMEOUT_S = 30
CALLER_VOICE = "filipp"
CALLER_SPEED = 1.0
PCM_RATE = 24000
FRAME_MS = 40
FRAME_BYTES = PCM_RATE * 2 * FRAME_MS // 1000
SPEECH_PEAK = 500
GREETING_TIMEOUT = 35.0
RESPONSE_TIMEOUT = 35.0
PLAYBACK_WAIT_CAP_S = 120.0
TOOL_GRACE = 8.0
VAD_CLOSE_SILENCE_S = 1.2
VAD_SETTLE_S = 2.0
END_TIMEOUT = 5.0
POLL_S = 0.05
TERMINAL_TYPES = frozenset({"call_ended", "error"})

FrameHook = Callable[[dict, dict], None]


def handler_reply_settled(handler: WebCallHandler) -> bool:
    origin = (handler._cp_response_origins or {}).get(handler._cp_active_response_id)
    reply = handler.provider_ws.reply if handler.provider_ws is not None else None
    native_pending = (
        reply is not None
        and not reply.cancelled
        and reply.origin == handler._cp_reply_request_origin()
        and reply.task is not None
        and not reply.task.done()
    )
    return (
        handler._cp_turn_settled()
        and (origin is None or origin.completion_status is not None)
        and not native_pending
        and not handler.tool_runner.has_in_flight
        and all(task is None or task.done() for task in (handler._control_task, handler._cp_tail_task))
    )


def synth(text: str, speed: float = CALLER_SPEED, voice: str = CALLER_VOICE) -> bytes:
    response = httpx2.post(
        TTS_URL,
        headers={"Authorization": f"Api-Key {CONFIG.YANDEX_API_KEY}"},
        data={
            "text": text,
            "lang": "ru-RU",
            "voice": voice,
            "speed": str(speed),
            "format": "lpcm",
            "sampleRateHertz": str(TTS_RATE),
            "folderId": CONFIG.YANDEX_FOLDER_ID,
        },
        timeout=TTS_TIMEOUT_S,
    )
    response.raise_for_status()
    return response.content


def to_pcm24(lpcm48k: bytes) -> bytes:
    cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "s16le", "-ar", str(TTS_RATE), "-ac", "1",
           "-i", "-", "-f", "s16le", "-ar", str(PCM_RATE), "-ac", "1", "-"]  # fmt: skip
    proc = subprocess.run(cmd, input=lpcm48k, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg: {proc.stderr.decode(errors='ignore')[:200]}")
    return proc.stdout


def caller_clip(text: str, speed: float = CALLER_SPEED) -> bytes:
    return to_pcm24(synth(text, speed))


def frame_peak(block: bytes) -> int:
    return max(
        (abs(int.from_bytes(block[j : j + 2], "little", signed=True)) for j in range(0, len(block) - 1, 2)),
        default=0,
    )


def trailing_silence_seconds(pcm: bytes) -> float:
    for i in range(len(pcm) - FRAME_BYTES, -1, -FRAME_BYTES):
        if frame_peak(pcm[i : i + FRAME_BYTES]) > SPEECH_PEAK:
            return (len(pcm) - i - FRAME_BYTES) / FRAME_BYTES * FRAME_MS / 1000
    return 0.0


def leading_silence_seconds(pcm: bytes) -> float:
    for i in range(0, len(pcm), FRAME_BYTES):
        if frame_peak(pcm[i : i + FRAME_BYTES]) > SPEECH_PEAK:
            return i / FRAME_BYTES * FRAME_MS / 1000
    return 0.0


def fold_transcript_events(events: list[dict]) -> list[dict]:
    folded = []
    sequences = {}
    last_transcript = None
    for event in events:
        if event["type"] != "transcript":
            folded.append(event)
            continue
        sequence = event.get("sequence")
        index = sequences.get(sequence) if sequence is not None else None
        if (
            sequence is None
            and event.get("replaces_open_turn")
            and last_transcript is not None
            and folded[last_transcript].get("speaker") == event.get("speaker")
        ):
            index = last_transcript
        if index is None:
            if sequence is not None:
                sequences[sequence] = len(folded)
            last_transcript = len(folded)
            folded.append(event)
        elif folded[index].get("speaker") == event.get("speaker") and (
            folded[index].get("text") != event.get("text")
            or ("interrupted" in event and folded[index].get("interrupted", False) != event["interrupted"])
        ):
            amended = {**folded[index], "text": event.get("text", "")}
            if "interrupted" in event:
                amended["interrupted"] = event["interrupted"]
            if "at" in event:
                amended["amended_at"] = event["at"]
            folded[index] = amended
    return folded


def ws_url(assistant_id: str, base_url: str = API_BASE_URL) -> str:
    return f"{base_url.replace('http', 'ws', 1)}/api/playground/web-call?assistant_id={assistant_id}"


def subprotocols(token: str) -> list[str]:
    return [f"{TOKEN_SUBPROTOCOL_PREFIX}{token}", APP_SUBPROTOCOL]


def bearer_token(auth: dict) -> str:
    return auth["Authorization"].removeprefix("Bearer ")


def audio_frame(pcm: bytes) -> dict:
    return {"type": "audio", "audio": base64.b64encode(pcm).decode()}


def observed_frame(frame: dict) -> dict:
    event = {key: value for key, value in frame.items() if key != "audio"}
    event["at"] = time.monotonic()
    if frame.get("type") == "audio":
        event["bytes"] = len(base64.b64decode(frame.get("audio", "")))
    return event


SILENCE_FRAME = audio_frame(b"\x00" * FRAME_BYTES)


@dataclass
class WebCall:
    ws: object
    started: float = field(default_factory=time.monotonic)
    events: list[dict] = field(default_factory=list)
    hooks: list[FrameHook] = field(default_factory=list)
    send_hooks: list[FrameHook] = field(default_factory=list)
    audio_bytes: int = 0
    ended: bool = False
    closed: bool = False
    error: str | None = None
    ended_frame: dict | None = None
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    playback: AudioBuffer | None = None

    async def receive(self) -> None:
        try:
            async for raw in self.ws:
                frame = json.loads(raw)
                event = observed_frame(frame)
                if frame.get("type") == "audio":
                    self.audio_bytes += event["bytes"]
                self.events.append(event)
                for hook in self.hooks:
                    hook(frame, event)
                if frame.get("type") == "error":
                    self.error = frame.get("message") or "assistant error frame"
                if frame.get("type") in TERMINAL_TYPES and not self.ended:
                    self.ended = True
                    self.ended_frame = frame
        except websockets.ConnectionClosed as exc:
            if not self.ended:
                self.error = self.error or f"connection closed: {exc}"
        finally:
            self.closed = True
            self.done.set()

    async def send(self, frame: dict, clip_offset_bytes: int | None = None) -> None:
        async with self.send_lock:
            await self.ws.send(json.dumps(frame))
            if self.send_hooks:
                event = observed_frame(frame)
                if clip_offset_bytes is not None:
                    event["clip_offset_bytes"] = clip_offset_bytes
                for hook in self.send_hooks:
                    hook(frame, event)

    async def send_pcm(self, pcm: bytes) -> float:
        for i in range(0, len(pcm), FRAME_BYTES):
            await self.send(audio_frame(pcm[i : i + FRAME_BYTES]), i)
            await asyncio.sleep(FRAME_MS / 1000)
        return time.monotonic()

    async def send_silence(self, seconds: float) -> None:
        for _ in range(int(seconds * 1000 / FRAME_MS)):
            await self.send(SILENCE_FRAME)
            await asyncio.sleep(FRAME_MS / 1000)

    async def speak(self, pcm: bytes, close_silence_s: float = VAD_CLOSE_SILENCE_S) -> float:
        sent_at = await self.send_pcm(pcm)
        await self.send_silence(close_silence_s)
        return sent_at

    async def linger(self, seconds: float) -> None:
        for _ in range(int(seconds * 1000 / FRAME_MS)):
            if self.ended:
                return
            with contextlib.suppress(Exception):
                await self.send(SILENCE_FRAME)
            await asyncio.sleep(FRAME_MS / 1000)

    async def wait_until(self, predicate: Callable[["WebCall"], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while not predicate(self):
            if self.closed or time.monotonic() >= deadline:
                return predicate(self)
            await asyncio.sleep(POLL_S)
        return True

    async def wait_started(self, timeout: float) -> bool:
        return await self.wait_until(lambda call: call.has("session.started"), timeout)

    async def wait_greeting(self, timeout: float = GREETING_TIMEOUT, settle_s: float = VAD_SETTLE_S) -> bool:
        await self.wait_until(lambda call: call.ended or bool(call.assistant_transcripts()), timeout)
        greeted = bool(self.assistant_transcripts())
        if greeted and not self.ended and not self.closed:
            await asyncio.sleep(settle_s)
        return greeted

    async def wait_reply(self, since: float, timeout: float = RESPONSE_TIMEOUT) -> bool:
        return await self.wait_until(lambda call: bool(call.assistant_transcripts(since)), timeout)

    async def wait_response(self, since: float, timeout: float = RESPONSE_TIMEOUT) -> bool:
        return await self.wait_until(
            lambda call: call.ended or bool(call.assistant_transcripts(since)) or bool(call.tool_names(since)), timeout
        )

    async def wait_audio_after(self, since: float, timeout: float = RESPONSE_TIMEOUT) -> bool:
        return await self.wait_until(lambda call: call.first_audio_after(since) is not None, timeout)

    async def wait_audible_since(self, index: int, timeout: float = RESPONSE_TIMEOUT) -> bool:
        return await self.wait_until(lambda call: any(e["bytes"] for e in call.of_type("audio")[index:]), timeout)

    async def end(self, timeout: float = END_TIMEOUT) -> None:
        with contextlib.suppress(Exception):
            await self.send({"type": "end"})
        await self.wait_until(lambda call: call.ended, timeout)

    def playback_drained(self, now: float) -> bool:
        return self.playback is None or self.playback.drained(now)

    async def drain_playback(self, timeout: float) -> bool:
        try:
            async with asyncio.timeout(timeout):
                while not self.playback_drained(time.monotonic()):
                    await asyncio.sleep(POLL_S)
        except TimeoutError:
            self.error = self.error or "recorded playback did not drain within QA budget"
            return False
        return True

    def has(self, kind: str) -> bool:
        return any(event["type"] == kind for event in self.events)

    def of_type(self, kind: str, since: float = 0.0) -> list[dict]:
        return [event for event in self.events if event["type"] == kind and event["at"] > since]

    def transcript(self) -> list[dict]:
        return fold_transcript_events([event for event in self.events if event["type"] == "transcript"])

    def assistant_transcripts(self, since: float = 0.0) -> list[dict]:
        return [event for event in self.of_type("transcript", since) if event.get("speaker") == "assistant"]

    def assistant_texts(self) -> list[str]:
        return [(event.get("text") or "").strip() for event in self.transcript() if event.get("speaker") == "assistant"]

    def tool_names(self, since: float = 0.0) -> list[str]:
        return [event.get("name", "") for event in self.of_type("tool_call", since)]

    def first_audio_after(self, since: float) -> float | None:
        return next((event["at"] for event in self.events if event["type"] == "audio" and event["at"] > since), None)

    def last_audio_at(self) -> float | None:
        return max((event["at"] for event in self.events if event["type"] == "audio"), default=None)


@asynccontextmanager
async def web_call(token: str, assistant_id: str, base_url: str = API_BASE_URL) -> AsyncIterator[WebCall]:
    async with websockets.connect(
        ws_url(assistant_id, base_url), subprotocols=subprotocols(token), max_size=None
    ) as ws:
        call = WebCall(ws)
        receiver = asyncio.create_task(call.receive())
        try:
            yield call
        finally:
            receiver.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await receiver
