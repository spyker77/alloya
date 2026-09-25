import asyncio
import logging
import os

import pytest

from src.config import CONFIG
from tests.e2e._kb_probe import GROUNDED, HEARD_STEMS, QUESTION, hits
from tests.e2e.conftest import CALLED, caller_rooms
from tests.e2e.seed import seed_kb_assistant
from tests.e2e.speaking_participant import (
    CALLER_SPEED,
    CALLER_VOICE,
    SAMPLE_RATE,
    speaking_participant,
    speech_pcm,
)

pytestmark = [pytest.mark.e2e, pytest.mark.concurrency]

CONCURRENCY = int(os.environ.get("CALL_CONCURRENCY", "10"))
ROOM_WAIT_S = 40

logger = logging.getLogger(__name__)


async def _speak_into(room: str, pcm: bytes) -> bool:
    try:
        async with speaking_participant(
            CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
            CONFIG.LIVEKIT_API_KEY,
            CONFIG.LIVEKIT_API_SECRET,
            room,
            f"probe-{room}",
        ) as say:
            await asyncio.sleep(5)
            await say.pcm(pcm)
        return True
    except Exception as exc:
        logger.warning(f"probe into {room} failed: {exc}")
        return False


async def test_concurrent_inbound_calls(
    dial_loopback,
    livekit_ready,
    assistant_transcripts,
    workspace_messages,
    workspace_calls,
):
    workspace_id, _assistant_id = await seed_kb_assistant(CALLED, False)
    rooms = [f"e2e-conc-{i}" for i in range(CONCURRENCY)]

    before = await caller_rooms()
    await asyncio.gather(*(dial_loopback(room=room) for room in rooms))

    opened: set[str] = set()
    for _ in range(ROOM_WAIT_S):
        opened = await caller_rooms() - before
        if len(opened) >= CONCURRENCY:
            break
        await asyncio.sleep(1)

    clip = speech_pcm(QUESTION, SAMPLE_RATE, CALLER_VOICE, CALLER_SPEED)
    established = 0
    for _ in range(20):
        established = await workspace_calls(workspace_id)
        if established >= CONCURRENCY:
            break
        await asyncio.sleep(1)

    spoke = sum(await asyncio.gather(*(_speak_into(room, clip) for room in rooms)))

    heard = grounded = 0
    for _ in range(45):
        heard = hits(await workspace_messages(workspace_id), HEARD_STEMS)
        grounded = hits(await assistant_transcripts(workspace_id), GROUNDED)
        if grounded >= CONCURRENCY:
            break
        await asyncio.sleep(1)

    logger.warning(
        f"CONCURRENCY {CONCURRENCY} — rooms {len(opened)}/{CONCURRENCY}, calls ESTABLISHED "
        f"{established}/{CONCURRENCY}, probes published {spoke}/{CONCURRENCY}, caller heard "
        f"{heard}/{CONCURRENCY}, grounded answers {grounded}/{CONCURRENCY}"
    )

    assert established >= CONCURRENCY
    assert heard >= CONCURRENCY
    assert grounded >= CONCURRENCY
