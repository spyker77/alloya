import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.enums.telephony import SpeakerEnum
from src.infrastructure.db import engine
from src.models.call import Call
from src.models.message import Message
from tests.e2e.caller import speaking_caller
from tests.e2e.fake_yandex import ANSWER, BARGE_UTTERANCE

pytestmark = [pytest.mark.e2e, pytest.mark.barge]


async def test_a_barged_in_answer_is_persisted_as_cut_not_as_fully_heard(
    seeded_workspace,
    dial_and_await_room,
    provider_shape,
):
    await provider_shape(script="1", barge=True)
    caller_room = "e2e-barge"
    room = await dial_and_await_room(room=caller_room)
    assert room

    seen: list[Message] = []
    async with speaking_caller(caller_room, "barge-caller") as turn:
        await turn()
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
    assert cut[0].sequence < barges[0].sequence
    assert not any(message.content == ANSWER and message.sequence < barges[0].sequence for message in seen)
