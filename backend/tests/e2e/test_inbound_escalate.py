import asyncio
import logging
import time

import pytest
from livekit import api
from sqlalchemy import select
from tests.e2e.caller import speaking_caller
from tests.e2e.conftest import ESCALATE_OPERATOR, await_participant, room_names
from tests.e2e.fake_speechkit import FINAL_TEXT, PARTIAL_TEXT
from tests.e2e.speaking_participant import speaking_participant

from src.config import CONFIG
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import CallStatusEnum, SpeakerEnum
from src.handlers.call_helpers.constants import LIMITS
from src.infrastructure.db import db_context
from src.infrastructure.livekit import livekit_api
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.cost_event import CostEvent
from src.models.message import Message
from src.services.call_session import HEARTBEAT_INTERVAL_SECONDS

logger = logging.getLogger(__name__)


pytestmark = [pytest.mark.e2e, pytest.mark.escalate]

OPERATOR = ESCALATE_OPERATOR
OPERATOR_IDENTITY = f"transfer-{OPERATOR}"  # LiveKitControlClient.transfer_call names the leg it dials in
OPERATOR_HANGUP_GRACE_SECONDS = 60.0
SPEAKING_IDENTITY = "operator-voice"
CONVERSATION_SECONDS = HEARTBEAT_INTERVAL_SECONDS + 5
SPEECH_SECONDS = 6.0
PAUSE_SECONDS = 4.0
SPEECH_HZ = 1777


async def test_escalated_call_survives_and_bills_the_whole_conversation(
    escalating_workspace,
    dial_and_await_room,
    loopback_trunk,
    finalized_call,
    provider_shape,
    classifier_shape,
):
    await provider_shape(script="1")
    await classifier_shape(action="escalate")
    caller_room = "e2e-escalate"
    call_room = await dial_and_await_room(room=caller_room)
    assert call_room
    async with speaking_caller(caller_room, "escalate-caller") as turn:
        await turn()
        assert await await_participant(call_room, OPERATOR_IDENTITY)

    rooms = await room_names()
    logger.warning("rooms mid-escalation: %s", rooms)
    assert rooms

    live = await _live_call(escalating_workspace, call_room)
    assert live is not None
    before = await _session_heartbeat(live.id)
    assert before is not None

    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        call_room,
        SPEAKING_IDENTITY,
    ) as say:
        assert await await_participant(call_room, SPEAKING_IDENTITY)
        conversation_over = time.monotonic() + CONVERSATION_SECONDS
        while time.monotonic() < conversation_over:
            await say(SPEECH_SECONDS, SPEECH_HZ)
            await asyncio.sleep(PAUSE_SECONDS)

    after = await _session_heartbeat(live.id)
    assert after > before
    async with db_context() as db:
        still = (await db.execute(select(Call).where(Call.id == live.id))).scalar_one()
    assert still.status == CallStatusEnum.PROCESSING

    call = await _await_finalized(finalized_call, escalating_workspace, call_room)

    assert call.duration > 0
    details = call.cost_details or {}
    leg = details.get("transfer_leg")
    assert leg is not None
    assert leg["to"] == OPERATOR
    assert leg["seconds"] >= 0

    assert leg["at_ms"] is not None
    assert 0 < leg["at_ms"] <= call.recording_duration * 1000
    assert call.duration < LIMITS.MAX_CALL_LENGTH
    assert leg["seconds"] < OPERATOR_HANGUP_GRACE_SECONDS
    logger.warning("finalized transferred call: duration=%s transfer_leg=%s", call.duration, leg)

    async with db_context() as db:
        messages = list(
            (await db.execute(select(Message).where(Message.call_id == call.id).order_by(Message.sequence))).scalars()
        )
        costs = list(
            (
                await db.execute(
                    select(CostEvent).where(
                        CostEvent.call_id == call.id,
                        CostEvent.category == CostCategoryEnum.HANDOVER_TRANSCRIPTION,
                    )
                )
            ).scalars()
        )
    logger.warning("HANDOVER TRANSCRIPT: %s", [(m.speaker.value, m.content) for m in messages])

    transcribed = [m for m in messages if m.speaker in (SpeakerEnum.CALLER, SpeakerEnum.OPERATOR)]
    assert any(m.content for m in transcribed)
    finals = [m for m in transcribed if m.content == FINAL_TEXT]
    assert finals
    for speaker in {m.speaker for m in finals}:
        for_speaker = [m.content for m in transcribed if m.speaker is speaker]
        assert PARTIAL_TEXT not in for_speaker
    assert costs
    assert costs[0].amount_minor > 0


async def _await_finalized(finalized_call, workspace_id, call_room):
    lk = livekit_api()
    try:  # ONLY the operator hangs up; the caller keeps holding the line, as a real caller would
        await lk.room.remove_participant(api.RoomParticipantIdentity(room=call_room, identity=OPERATOR_IDENTITY))
    finally:
        await lk.aclose()
    # transfer_leg lands on the COMPLETED row before the recording finishes encoding, so wait for both.
    return await finalized_call(
        workspace_id,
        lambda row: (
            row.call_sid == call_room
            and (row.cost_details or {}).get("transfer_leg") is not None
            and row.recording_duration is not None
        ),
        timeout=OPERATOR_HANGUP_GRACE_SECONDS,
    )


async def _live_call(workspace_id, call_room):
    async with db_context() as db:
        rows = await db.execute(
            select(Call).where(
                Call.workspace_id == workspace_id,
                Call.status == CallStatusEnum.PROCESSING,
                Call.call_sid == call_room,
            )
        )
        return rows.scalars().first()


async def _session_heartbeat(call_id):
    async with db_context() as db:
        row = (
            (
                await db.execute(
                    select(CallSession).where(CallSession.call_id == call_id).order_by(CallSession.created_at)
                )
            )
            .scalars()
            .first()
        )
    return row.last_heartbeat_at if row else None
