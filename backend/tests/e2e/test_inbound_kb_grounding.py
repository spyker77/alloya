import asyncio
import base64
import logging
import os
import time

import orjson
import pytest
import websockets

from src.config import CONFIG
from src.handlers.call_helpers.session import BROWSER_AUDIO_FORMAT
from tests.e2e._kb_probe import GROUNDED, HEARD_STEMS, INVENTED, QUESTION, heard_answer, hits
from tests.e2e.conftest import login, ws_subprotocols, ws_url
from tests.e2e.seed import WEB_CALLER_PASSWORD, seed_dashboard_user
from tests.e2e.speaking_participant import CALLER_SPEED, CALLER_VOICE, speaking_participant, speech_pcm

pytestmark = [pytest.mark.e2e, pytest.mark.kbgrounding]


WEB_RATE = BROWSER_AUDIO_FORMAT["rate"]
WEB_FRAME = WEB_RATE * 2 * 20 // 1000
TRAILING_SILENCE_S = 1.2
RUNS = int(os.environ.get("KB_GROUNDING_RUNS", "1"))
logger = logging.getLogger(__name__)
MAX_TELEPHONY_DEFICIT = 0.25


async def _grew(fetch, workspace_id, needles, floor: int, timeout=30) -> bool:
    for _ in range(timeout):
        if hits(await fetch(workspace_id), needles) > floor:
            return True
        await asyncio.sleep(1)
    return False


async def _telephony_arm(
    dial_and_await_room,
    assistant_transcripts,
    workspace_messages,
    workspace_id,
    room,
) -> tuple[bool, bool]:
    heard_floor = hits(await workspace_messages(workspace_id), HEARD_STEMS)
    grounded_floor = hits(await assistant_transcripts(workspace_id), GROUNDED)
    invented_floor = hits(await assistant_transcripts(workspace_id), INVENTED)

    if not await dial_and_await_room(room=room):
        return False, False

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        room,
        "kb-probe",
    ) as say:
        await asyncio.sleep(5)
        sent = time.monotonic()
        await say.text(QUESTION)
        heard = await _grew(workspace_messages, workspace_id, HEARD_STEMS, heard_floor)
        grounded = heard and await _grew(assistant_transcripts, workspace_id, GROUNDED, grounded_floor)
        received = await heard_answer(say.line, sent) if grounded else ""
        logger.warning(f"Telephone receiver heard: {received!r}")
        grounded = grounded and bool(hits([received], GROUNDED))
        assert not hits([received], INVENTED)
    assert hits(await assistant_transcripts(workspace_id), INVENTED) == invented_floor
    return heard, grounded


async def _web_arm(assistant_id, token) -> bool:
    heard: list[str] = []
    async with websockets.connect(
        ws_url(f"/api/playground/web-call?assistant_id={assistant_id}"),
        subprotocols=ws_subprotocols(token),
        max_size=None,
    ) as ws:

        async def pump() -> None:
            async for raw in ws:
                message = orjson.loads(raw)
                if message.get("type") == "transcript" and message.get("speaker") == "assistant":
                    heard.append(message.get("text", ""))

        reader = asyncio.create_task(pump())
        try:
            await asyncio.sleep(3)
            pcm = await asyncio.to_thread(speech_pcm, QUESTION, WEB_RATE, CALLER_VOICE, CALLER_SPEED)
            pcm += b"\x00" * int(WEB_RATE * TRAILING_SILENCE_S) * 2
            for at in range(0, len(pcm), WEB_FRAME):
                frame = base64.b64encode(pcm[at : at + WEB_FRAME]).decode()
                await ws.send(orjson.dumps({"type": "audio", "audio": frame}).decode())
                await asyncio.sleep(0.02)
            for _ in range(30):
                if hits(heard, GROUNDED):
                    break
                await asyncio.sleep(1)
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    return bool(hits(heard, GROUNDED))


async def test_kb_grounding_over_telephony_matches_the_web_leg(
    dial_and_await_room,
    livekit_ready,
    assistant_transcripts,
    workspace_messages,
    seeded_kb_workspace,
):
    workspace_id, assistant_id = seeded_kb_workspace
    token = await login(await seed_dashboard_user(workspace_id), WEB_CALLER_PASSWORD)

    tel_heard = tel_hits = web_hits = 0
    for run in range(RUNS):
        heard, grounded = await _telephony_arm(
            dial_and_await_room,
            assistant_transcripts,
            workspace_messages,
            workspace_id,
            f"e2e-kb-{run}",
        )
        tel_heard += heard
        tel_hits += grounded
        web_hits += await _web_arm(assistant_id, token)

    web_rate = web_hits / RUNS
    tel_rate = tel_hits / tel_heard if tel_heard else 0.0
    logger.warning(
        f"KB grounding, {RUNS} paired runs — web {web_hits}/{RUNS} ({web_rate:.0%}), "
        f"telephony {tel_hits}/{tel_heard} ({tel_rate:.0%}) of runs where the question landed; "
        f"caller heard on {tel_heard}/{RUNS} telephony dials"
    )

    assert web_hits
    assert tel_heard >= max(1, RUNS // 2)
    assert tel_rate >= web_rate - MAX_TELEPHONY_DEFICIT
