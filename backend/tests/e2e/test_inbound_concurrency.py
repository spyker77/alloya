import asyncio
import logging
import os
import time

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.telephony import MessageKindEnum, SpeakerEnum
from src.infrastructure.db import engine
from src.models.call import Call
from src.models.message import Message
from tests.e2e._kb_probe import GROUNDED, HEARD_STEMS, QUESTION, heard_answer, hits
from tests.e2e.conftest import caller_rooms
from tests.e2e.speaking_participant import (
    CALLER_SPEED,
    CALLER_VOICE,
    SAMPLE_RATE,
    speaking_participant,
    speech_pcm,
)
from tests.e2e.turn_tape import first_audible_at

pytestmark = [pytest.mark.e2e, pytest.mark.concurrency]

CONCURRENCY = int(os.environ.get("CALL_CONCURRENCY", "10"))
ROOM_WAIT_S = 40

logger = logging.getLogger(__name__)


def _matched_calls(messages, speaker: SpeakerEnum, needles: tuple[str, ...]) -> set:
    return {call_id for call_id, owner, content in messages if owner == speaker and hits([content], needles)}


async def _messages(workspace_id) -> list:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        rows = await db.execute(
            select(Message.call_id, Message.speaker, Message.content)
            .join(Call, Message.call_id == Call.id)
            .where(
                Call.workspace_id == workspace_id,
                Message.kind == MessageKindEnum.SPEECH,
                Message.interrupted.is_(False),
            )
        )
        return list(rows.all())


def test_concurrency_outcomes_cannot_count_duplicates_or_the_wrong_speaker():
    rows = [
        ("first", SpeakerEnum.CALLER, QUESTION),
        ("first", SpeakerEnum.ASSISTANT, "Цена 1500 рублей"),
        ("first", SpeakerEnum.ASSISTANT, "Повторяю, 1500 рублей"),
        ("first", SpeakerEnum.ASSISTANT, "Итого 1500 рублей"),
        ("second", SpeakerEnum.ASSISTANT, QUESTION),
        ("second", SpeakerEnum.CALLER, "Цена 1500 рублей?"),
        ("third", SpeakerEnum.CALLER, QUESTION),
    ]
    heard = _matched_calls(rows, SpeakerEnum.CALLER, HEARD_STEMS)
    answered = _matched_calls(rows, SpeakerEnum.ASSISTANT, GROUNDED)
    assert heard == {"first", "third"}
    assert answered == {"first"}
    assert heard & answered == {"first"}


async def _speak_into(room: str, pcm: bytes, finished: asyncio.Event) -> bool:
    try:
        async with speaking_participant(
            CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
            CONFIG.LIVEKIT_API_KEY,
            CONFIG.LIVEKIT_API_SECRET,
            room,
            f"probe-{room}",
        ) as say:
            await asyncio.sleep(5)
            await say.pcm(pcm, trailing_silence_s=0.0)
            sent = time.monotonic()
            await finished.wait()
            text = await heard_answer(say.line, sent)
            audible = first_audible_at(say.line.heard, sent)
            logger.warning(
                f"probe {room}: first post-question audio {audible - sent if audible else None}s; heard={text!r}"
            )
            return bool(hits([text], GROUNDED))
    except Exception as exc:
        logger.warning(f"probe into {room} failed: {exc}")
        return False


async def test_concurrent_inbound_calls(
    dial_loopback,
    livekit_ready,
    workspace_calls,
    seeded_kb_workspace,
):
    workspace_id, _assistant_id = seeded_kb_workspace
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

    finished = asyncio.Event()
    probes = [asyncio.create_task(_speak_into(room, clip, finished)) for room in rooms]
    heard, answered = set(), set()
    messages = []
    try:
        for _ in range(45):
            messages = await _messages(workspace_id)
            heard = _matched_calls(messages, SpeakerEnum.CALLER, HEARD_STEMS)
            answered = _matched_calls(messages, SpeakerEnum.ASSISTANT, GROUNDED)
            if len(heard & answered) >= CONCURRENCY:
                break
            await asyncio.sleep(1)
    finally:
        finished.set()
        heard_answers = sum(await asyncio.gather(*probes))
    grounded = heard & answered
    logger.info(f"Load-call speech: {messages!r}")

    logger.warning(
        f"CONCURRENCY {CONCURRENCY} — rooms {len(opened)}/{CONCURRENCY}, calls ESTABLISHED "
        f"{established}/{CONCURRENCY}, receivers with grounded answer audio {heard_answers}/{CONCURRENCY}, caller heard "
        f"{len(heard)}/{CONCURRENCY}, grounded calls {len(grounded)}/{CONCURRENCY}"
    )

    assert established >= CONCURRENCY
    assert heard_answers == CONCURRENCY
    assert len(heard) == CONCURRENCY
    assert len(grounded) == CONCURRENCY
