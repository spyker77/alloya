from unittest.mock import AsyncMock, Mock

from tests.handlers._factories import DrivenClock, make_web_handler

from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.caller_turn_engine import CommitCallerTurn, ConfirmCallerTurn
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.turn_tape import MAX_TAPE_ENTRIES, TapeEventEnum, TurnStageEnum, TurnTape


def test_the_tape_records_every_kind_in_order_with_milliseconds():
    tape = TurnTape()

    tape.note_speech(1.0, 0)
    tape.note_eou(2.2, 1, 0, 0.99, 0.9934, True, 41)
    tape.note_commit(2.5, 1, EndpointReasonEnum.MODEL.value, False, 2.1)
    tape.note_confirm(2.6, 1, EndpointReasonEnum.CAP.value)
    tape.note_request(2.75, 1)
    tape.note_response(2.9, 1, "resp_1")
    tape.note_transcript(2.9, 1, ("item_1", 0), "Сколько стоит", "Сколько стоит", False, False, 0)
    tape.note_reject(3.1, 1, "Сколько стоит")
    tape.note_stage(3.2, 1, TurnStageEnum.RESCUE_PLAYBACK)

    assert [entry["kind"] for entry in tape.to_list()] == [kind.value for kind in TapeEventEnum]
    assert tape.to_list()[1] == {
        "kind": "eou",
        "at_ms": 2200,
        "caller_turn": 1,
        "rung": 0,
        "threshold": 0.99,
        "probability": 0.993,
        "complete": True,
        "scoring_ms": 41,
    }
    assert tape.to_list()[2] == {
        "kind": "commit",
        "at_ms": 2500,
        "caller_turn": 1,
        "reason": "model",
        "provisional": False,
        "vad_closed_at_ms": 2100,
    }
    assert tape.to_list()[5] == {"kind": "response", "at_ms": 2900, "caller_turn": 1, "response_id": "resp_1"}
    assert tape.to_list()[6]["source"] == ["item_1", 0]


def test_the_tape_is_bounded():
    tape = TurnTape()

    for index in range(MAX_TAPE_ENTRIES + 25):
        tape.note_speech(float(index), index)

    entries = tape.to_list()
    assert len(entries) == MAX_TAPE_ENTRIES
    assert entries[0]["caller_turn"] == 25


def _quiet_web_handler():
    handler = make_web_handler(clock=DrivenClock())
    handler.realtime = YandexRealtimeProvider()
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._cp_commit_assistant_turn = AsyncMock()
    handler._cp_persist_audio_history = AsyncMock()
    handler._cp_record_response_usage = AsyncMock()
    handler._cp_spawn_control_tail = Mock()
    handler._cp_send_provider = AsyncMock()
    return handler


async def test_the_plane_tapes_commits_confirmations_speech_and_transcripts():
    handler = _quiet_web_handler()
    handler._cp_on_caller_turn()

    await handler._cp_run_caller_intent(CommitCallerTurn(EndpointReasonEnum.MODEL, 0.99, 1.0, 0, True))
    await handler._cp_run_caller_intent(ConfirmCallerTurn(EndpointReasonEnum.MODEL, 0.99, 0))
    handler.clock.advance(0.4)
    await handler._cp_ingest_caller_transcript({"item_id": "item_1", "transcript": "Сколько стоит стрижка?"})

    kinds = [entry["kind"] for entry in handler.tape.to_list()]
    assert kinds[:2] == ["commit", "confirm"]
    assert handler.tape.to_list()[0]["vad_closed_at_ms"] == 1000
    assert kinds[-1] == "transcript"
    transcript = handler.tape.to_list()[-1]
    assert transcript["raw"] == "Сколько стоит стрижка?"
    assert transcript["delta"] == "Сколько стоит стрижка?"
    assert transcript["ambiguous"] is False
    assert transcript["source"] == ["item_1", 0]
    assert handler.tape.to_list()[0]["provisional"] is True


async def test_the_web_call_ended_frame_carries_the_tape():
    handler = make_web_handler(clock=DrivenClock())
    handler.tape.note_speech(0.5, 0)

    payload = handler._call_ended_payload("client_end")

    assert payload["turn_tape"] == [{"kind": "speech", "at_ms": 500, "caller_turn": 0}]


def test_stage_stamps_list_separately_and_carry_no_text():
    tape = TurnTape()

    tape.note_transcript(1.0, 1, ("item_1", 0), "Сколько стоит", "Сколько стоит", False, False, 0)
    tape.note_stage(1.5, 1, TurnStageEnum.SEARCH_STARTED)
    tape.note_stage(2.25, 1, TurnStageEnum.SEARCH_DONE)

    assert tape.stages() == [
        {"kind": "stage", "at_ms": 1500, "caller_turn": 1, "stage": "search_started"},
        {"kind": "stage", "at_ms": 2250, "caller_turn": 1, "stage": "search_done"},
    ]
    assert all("raw" not in entry for entry in tape.stages())
