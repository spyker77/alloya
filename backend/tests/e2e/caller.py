import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from tests.e2e.speaking_participant import SAMPLE_RATE, decode_to_pcm, speaking_participant

from src.config import CONFIG

CALLER_SPEECH_MS = 1200
TRAILING_SILENCE_S = 0.5
GREETING_SECONDS = 5
BETWEEN_TURNS_SECONDS = 2
CALLER_RECORDING = Path(__file__).with_name("caller-phrase.mp3")


def caller_speech_pcm(ms: int, sample_rate: int) -> bytes:
    return decode_to_pcm(CALLER_RECORDING.read_bytes(), sample_rate)[: sample_rate * ms // 1000 * 2]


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
