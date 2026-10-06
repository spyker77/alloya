import asyncio
import base64
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import orjson
from websockets.asyncio.client import ClientConnection

from src.config import CONFIG
from tests.e2e.audio import FRAME_MS
from tests.e2e.speaking_participant import SAMPLE_RATE, decode_to_pcm, speaking_participant

CALLER_SPEECH_MS = 1200
TRAILING_SILENCE_S = 0.5
GREETING_SECONDS = 5
BETWEEN_TURNS_SECONDS = 2
CALLER_RECORDING = Path(__file__).with_name("caller-phrase.mp3")
WEB_SAMPLE_RATE = 24000
WEB_FRAME_BYTES = WEB_SAMPLE_RATE * FRAME_MS // 1000 * 2


def caller_speech_pcm(ms: int, sample_rate: int) -> bytes:
    return decode_to_pcm(CALLER_RECORDING.read_bytes(), sample_rate)[: sample_rate * ms // 1000 * 2]


async def _send_web_frame(ws: ClientConnection, pcm: bytes) -> None:
    await ws.send(orjson.dumps({"type": "audio", "audio": base64.b64encode(pcm).decode()}).decode())
    await asyncio.sleep(FRAME_MS / 1000)


async def send_web_audio(ws: ClientConnection, pcm: bytes) -> None:
    for start in range(0, len(pcm), WEB_FRAME_BYTES):
        await _send_web_frame(ws, pcm[start : start + WEB_FRAME_BYTES])


async def send_web_silence(ws: ClientConnection, seconds: float, until: asyncio.Event) -> None:
    deadline = time.monotonic() + seconds
    silence = b"\x00" * WEB_FRAME_BYTES
    while not until.is_set() and time.monotonic() < deadline:
        await _send_web_frame(ws, silence)


@asynccontextmanager
async def speaking_caller(room: str, identity: str) -> AsyncIterator[Callable[[], Awaitable[None]]]:
    pcm = caller_speech_pcm(CALLER_SPEECH_MS, SAMPLE_RATE)
    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        room,
        identity,
    ) as say:
        await asyncio.sleep(GREETING_SECONDS)

        async def turn() -> None:
            await say.pcm(pcm, trailing_silence_s=TRAILING_SILENCE_S)

        yield turn


async def keep_talking(turn: Callable[[], Awaitable[None]], turns: int) -> None:
    for _ in range(turns):
        await turn()
        await asyncio.sleep(BETWEEN_TURNS_SECONDS)
