import asyncio
import time

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.telephony import SpeakerEnum
from src.infrastructure.db import engine
from src.models.call import Call
from src.models.message import Message
from tests.e2e.audio import REPLY_VOICE_HZ
from tests.e2e.caller import CALLER_SPEECH_MS, GREETING_SECONDS, caller_speech_pcm
from tests.e2e.fake_yandex import ANSWER, BARGE_UTTERANCE, DEFAULT_CALLER_SCRIPT
from tests.e2e.speaking_participant import SAMPLE_RATE, speaking_participant
from tests.e2e.turn_tape import tone_levels

pytestmark = [pytest.mark.e2e, pytest.mark.barge]


async def test_a_barged_in_answer_is_persisted_as_cut_not_as_fully_heard(
    seeded_workspace,
    dial_and_await_room,
    provider_shape,
    provider_status,
):
    await provider_shape(script="barge", audible=True, audio_ms=6000, stream_ms=20)
    caller_room = "e2e-barge"
    room = await dial_and_await_room(room=caller_room)
    assert room

    seen: list[Message] = []
    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        caller_room,
        "barge-caller",
    ) as say:
        await asyncio.sleep(GREETING_SECONDS + 2)
        pcm = caller_speech_pcm(CALLER_SPEECH_MS, SAMPLE_RATE)
        await say.pcm(pcm, trailing_silence_s=0.5)
        async with asyncio.timeout(15):
            while True:
                provider = await provider_status()
                inputs = {
                    event["item_id"]
                    for event in provider["transcripts"]
                    if event["caller"] and event["text"] == DEFAULT_CALLER_SCRIPT
                }
                if any(reply["input_item_id"] in inputs and reply["text"] == ANSWER for reply in provider["replies"]):
                    break
                await asyncio.sleep(0.02)
            answer_known_at = time.monotonic()
            while not any(
                at > answer_known_at and level > 300 for at, level in tone_levels(say.line.heard_pcm, REPLY_VOICE_HZ)
            ):
                await asyncio.sleep(0.02)
        await say.pcm(pcm, trailing_silence_s=0.5)
        for _ in range(45):
            async with AsyncSession(engine, expire_on_commit=False) as db:
                seen = list(
                    await db.scalars(
                        select(Message)
                        .join(Call, Message.call_id == Call.id)
                        .where(Call.workspace_id == seeded_workspace, Call.call_sid == room)
                        .order_by(Message.sequence)
                    )
                )
            if any(message.interrupted for message in seen) and any(
                message.speaker == SpeakerEnum.CALLER and message.content == BARGE_UTTERANCE for message in seen
            ):
                break
            await asyncio.sleep(1)

    barges = [
        message for message in seen if message.speaker == SpeakerEnum.CALLER and message.content == BARGE_UTTERANCE
    ]
    assert len(barges) == 1
    cut = [message for message in seen if message.speaker == SpeakerEnum.ASSISTANT and message.interrupted]
    assert len(cut) == 1
    first_caller = next(
        message
        for message in seen
        if message.speaker == SpeakerEnum.CALLER and message.content == DEFAULT_CALLER_SCRIPT
    )
    assert first_caller.sequence < cut[0].sequence < barges[0].sequence
    assert not any(message.content == ANSWER and message.sequence < barges[0].sequence for message in seen)
