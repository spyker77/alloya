from datetime import timedelta

from scripts.scan_turn_tapes import call_record, scan

from src.handlers.call_helpers.persistence import persist_turn_tape
from src.utils.time_utils import utcnow

SPOKE = [
    {"kind": "vad", "at_ms": 1000, "caller_turn": 0, "event": "speech_started"},
    {"kind": "vad", "at_ms": 2500, "caller_turn": 0, "event": "speech_ended"},
]
LOST_TURN = [
    *SPOKE,
    {
        "kind": "commit",
        "at_ms": 2600,
        "caller_turn": 1,
        "reason": "model",
        "provisional": True,
        "vad_closed_at_ms": 2500,
    },
    {"kind": "end", "at_ms": 20000, "caller_turn": 1, "reason": "user_hangup"},
]
ANSWERED_TURN = [
    *SPOKE,
    {
        "kind": "commit",
        "at_ms": 2600,
        "caller_turn": 1,
        "reason": "model",
        "provisional": False,
        "vad_closed_at_ms": 2500,
    },
    {"kind": "delivered", "at_ms": 3400, "caller_turn": 1, "item_id": "item_1", "audio_ms": 1800, "until_ms": 3500},
    {"kind": "end", "at_ms": 8000, "caller_turn": 1, "reason": "user_hangup"},
]


async def test_the_scan_flags_calls_whose_tape_shows_an_anomaly_or_whose_engine_tripped(create_call):
    recent = utcnow() - timedelta(hours=1)
    lost = await create_call(ended_at=recent)
    tripped = await create_call(ended_at=recent, cost_details={"compensations": {"invariant_remedy_on_answered": 1}})
    clean = await create_call(ended_at=recent, cost_details={"compensations": {"response_owed": 2}})
    stale = await create_call(ended_at=utcnow() - timedelta(days=3))
    for call, tape in ((lost, LOST_TURN), (tripped, ANSWERED_TURN), (clean, ANSWERED_TURN), (stale, LOST_TURN)):
        await persist_turn_tape(call.id, tape)

    _, flagged = await scan(24)

    kinds = {call.call_id: sorted({a.kind.value for a in call.anomalies} | set(call.tripwires)) for call in flagged}
    assert kinds[lost.id] == ["provisional_turn_unheard"]
    assert kinds[tripped.id] == ["invariant_remedy_on_answered"]
    assert clean.id not in kinds and stale.id not in kinds


async def test_one_calls_record_carries_its_tape_and_verdict_for_the_fixture_tool(create_call):
    call = await create_call(ended_at=utcnow())
    await persist_turn_tape(call.id, LOST_TURN)

    record = await call_record(call.id)

    assert record == {
        "leg": "telephony",
        "call_id": str(call.id),
        "anomalies": ["provisional_turn_unheard"],
        "tripwires": {},
        "turn_tape": LOST_TURN,
    }
