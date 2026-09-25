import array
import asyncio
import base64
import time

import orjson
import websockets

from src.ai.prompt_assembler import PromptModeEnum, assemble_system_prompt
from src.config import CONFIG
from src.handlers.call_helpers.provider import connect_realtime_ws
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.session import build_yandex_session_update
from src.utils.time_utils import utcnow

RATE = 24000
CHUNK_MS = 40
RECV_POLL_S = 0.2
TRIM_THRESHOLD = 600
TRIM_KEEP_MS = 40
PLAIN_PROMPT = "Ты дружелюбный ассистент. Отвечай кратко."

Event = tuple[float, str, dict]


def server_vad(silence_ms: int) -> dict:
    return {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": silence_ms}


def production_prompt(has_knowledge_base: bool) -> str:
    return assemble_system_prompt(
        user_prompt=(
            "Ты — администратор стоматологической клиники «Практика» на Ленинском проспекте 45. "
            "Работаем ежедневно с 9:00 до 21:00. Записываем на приём, консультируем по услугам и ценам."
        ),
        has_knowledge_base=has_knowledge_base,
        can_transfer_to_human=True,
        can_schedule_callback=True,
        mode=PromptModeEnum.VOICE,
        voice="marina",
        team_members=[{"name": "Ольга", "specialty": "ортодонтия"}],
        now=utcnow(),
    )


def trim_trailing_silence(pcm: bytes, thresh: int = TRIM_THRESHOLD, keep_ms: int = TRIM_KEEP_MS) -> bytes:
    a = array.array("h")
    a.frombytes(pcm)
    last = next((i for i in range(len(a) - 1, -1, -1) if abs(a[i]) > thresh), len(a) - 1)
    return a[: min(last + int(RATE * keep_ms / 1000), len(a))].tobytes()


async def send(ws, obj) -> None:
    await ws.send(orjson.dumps(obj).decode())


async def recv_loop(ws, t0: float, events: list[Event], stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=RECV_POLL_S)
        except TimeoutError:
            continue
        except websockets.ConnectionClosed as e:
            events.append((time.monotonic() - t0, f"!!CLOSED code={e.code}", {}))
            return
        ev = orjson.loads(raw)
        events.append((time.monotonic() - t0, ev.get("type", "?"), ev))


async def stream(ws, pcm: bytes) -> float:
    step = int(RATE * 2 * CHUNK_MS / 1000)
    for i in range(0, len(pcm), step):
        await send(ws, {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[i : i + step]).decode()})
        await asyncio.sleep(CHUNK_MS / 1000)
    return time.monotonic()


async def open_session(silence_ms: int | None, realistic: bool = False):
    url, headers = YandexRealtimeProvider().connection_params(CONFIG.REALTIME_MODEL)
    ws = await connect_realtime_ws(url, headers)
    await send(
        ws,
        build_yandex_session_update(
            voice="marina",
            amplua="neutral",
            system_message=production_prompt(True) if realistic else PLAIN_PROMPT,
            tools=[],
            turn_detection=None if silence_ms is None else server_vad(silence_ms),
            arm_turn_detection=True,
        ),
    )
    return ws
