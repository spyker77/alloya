import base64
from unittest.mock import AsyncMock, Mock

from src.enums.assistant import EndpointReasonEnum
from src.handlers.call_helpers.caller_turn_engine import CommitCallerTurn, ConfirmCallerTurn
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider
from src.handlers.call_helpers.turn_tape import (
    MAX_TAPE_ENTRIES,
    UNANSWERED_TURN_SECONDS,
    TapeAnomalyEnum,
    TapeEventEnum,
    TurnStageEnum,
    TurnTape,
    base64_size,
    tape_anomalies,
)
from tests.handlers._factories import DrivenClock, make_web_handler
from tests.handlers._simulation import LEGS, simulate

CROSS_CHECK_SEEDS = range(40)
TAPE_VISIBLE_DOUBLES = frozenset({"double_answer", "answer_over_ours"})


def test_the_tape_records_every_kind_in_order_with_milliseconds():
    tape = TurnTape()

    tape.note_speech(1.0, 0)
    tape.note_eou(2.2, 1, 7, 0, 0.99, 0.9934, True, 41)
    tape.note_commit(2.5, 1, EndpointReasonEnum.MODEL.value, False, 2.1)
    tape.note_confirm(2.6, 1, EndpointReasonEnum.CAP.value)
    tape.note_request(2.75, 1)
    tape.note_response(2.9, 1, "resp_1")
    tape.note_transcript(2.9, 1, ("item_1", 0), "Сколько стоит", "Сколько стоит", False, False, 0)
    tape.note_reject(3.1, 1, "Сколько стоит")
    tape.note_stage(3.2, 1, TurnStageEnum.RESCUE_PLAYBACK)
    tape.note_vad(3.3, 1, "speech_started")
    tape.note_provider(3.4, 1, {"type": "response.created", "response": {"id": "resp_2"}})
    tape.note_playout(3.5, 1, True)
    tape.note_played(3.6, 1, "item_2", 480)
    tape.note_line(3.7, 1, "Одну секунду.", 900, [["Одну", 0, 300], ["секунду.", 300, 900]])
    tape.note_delivered(3.8, 1, "item_2", 400)
    tape.note_end(3.9, 1, "user_hangup")

    assert [entry["kind"] for entry in tape.to_list()] == [kind.value for kind in TapeEventEnum]
    assert tape.to_list()[1] == {
        "kind": "eou",
        "at_ms": 2200,
        "caller_turn": 1,
        "score_id": 7,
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
    await handler._cp_run_caller_intent(ConfirmCallerTurn(EndpointReasonEnum.MODEL, 0.99, 0, 0.5))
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


def test_base64_sizes_are_the_decoded_byte_counts():
    for size in range(7):
        assert base64_size(base64.b64encode(b"x" * size).decode()) == size


def test_consecutive_deltas_of_one_item_coalesce_and_anything_between_them_splits_them():
    tape = TurnTape()
    audio = base64.b64encode(b"\x00" * 960).decode()

    tape.note_provider(1.0, 1, {"type": "response.output_text.delta", "item_id": "i1", "delta": "Добрый "})
    tape.note_provider(1.1, 1, {"type": "response.output_text.delta", "item_id": "i1", "delta": "день."})
    tape.note_provider(1.2, 1, {"type": "response.output_audio.delta", "item_id": "i1", "delta": audio})
    tape.note_provider(1.3, 1, {"type": "response.output_audio.delta", "item_id": "i1", "delta": audio})
    tape.note_vad(1.35, 1, "speech_started")
    tape.note_provider(1.4, 1, {"type": "response.output_audio.delta", "item_id": "i1", "delta": audio})
    tape.note_provider(1.5, 1, {"type": "response.output_audio.delta", "item_id": "i2", "delta": audio})

    entries = tape.to_list()
    assert [entry["kind"] for entry in entries] == ["provider", "provider", "vad", "provider", "provider"]
    assert entries[0]["event"] == {"type": "response.output_text.delta", "item_id": "i1", "delta": "Добрый день."}
    assert (entries[0]["at_ms"], entries[0]["until_ms"]) == (1000, 1100)
    assert entries[1]["event"] == {"type": "response.output_audio.delta", "item_id": "i1", "bytes": 1920}
    assert (entries[1]["at_ms"], entries[1]["until_ms"]) == (1200, 1300)
    assert entries[3]["event"]["bytes"] == 960
    assert entries[4]["event"]["item_id"] == "i2"


def test_session_events_keep_only_their_type_and_other_events_keep_their_payload():
    tape = TurnTape()
    done = {"type": "response.done", "response": {"id": "resp_1", "status": "cancelled", "output": []}}

    tape.note_provider(0.1, 0, {"type": "session.updated", "session": {"instructions": "длинный промпт"}})
    tape.note_provider(0.2, 0, done)

    assert [entry["event"] for entry in tape.to_list()] == [{"type": "session.updated"}, done]


def _vad(at_ms: int, event: str) -> dict:
    return {"kind": "vad", "at_ms": at_ms, "caller_turn": 0, "event": event}


def _commit(at_ms: int, provisional: bool) -> dict:
    return {
        "kind": "commit",
        "at_ms": at_ms,
        "caller_turn": 1,
        "reason": "model",
        "provisional": provisional,
        "vad_closed_at_ms": at_ms - 100,
    }


def _delivered(at_ms: int, item_id: str, audio_ms: int) -> dict:
    return {"kind": "delivered", "at_ms": at_ms, "caller_turn": 1, "item_id": item_id, "audio_ms": audio_ms}


def _end(at_ms: int) -> dict:
    return {"kind": "end", "at_ms": at_ms, "caller_turn": 1, "reason": "user_hangup"}


def _spoke(until_ms: int) -> list[dict]:
    return [_vad(1000, "speech_started"), _vad(until_ms, "speech_ended")]


UNANSWERED_MS = int(UNANSWERED_TURN_SECONDS * 1000)


def test_a_delivered_reply_is_one_entry_however_provider_audio_interleaves():
    tape = TurnTape()
    delta = base64.b64encode(bytes(960)).decode()
    for index in range(3):
        at = 4.0 + index * 0.02
        tape.note_provider(
            at, 1, {"type": "response.output_audio.delta", "item_id": "item_1", "response_id": "r", "delta": delta}
        )
        tape.note_delivered(at, 1, "item_1", 20)

    delivered = [entry for entry in tape.to_list() if entry["kind"] == "delivered"]

    assert delivered == [
        {"kind": "delivered", "at_ms": 4000, "caller_turn": 1, "item_id": "item_1", "audio_ms": 60, "until_ms": 4040}
    ]


def test_a_provisional_commit_nothing_confirms_is_an_unheard_turn():
    tape = [*_spoke(2500), _commit(2600, True), _end(2600 + UNANSWERED_MS)]

    assert [anomaly.kind for anomaly in tape_anomalies(tape)] == [TapeAnomalyEnum.PROVISIONAL_TURN_UNHEARD]


def test_a_confirmed_provisional_commit_that_is_answered_raises_nothing():
    confirm = {"kind": "confirm", "at_ms": 2800, "caller_turn": 1, "reason": "model"}
    tape = [*_spoke(2500), _commit(2600, True), confirm, _delivered(3500, "item_1", 1200), _end(6000)]

    assert tape_anomalies(tape) == []


def test_a_committed_turn_nothing_answers_is_unanswered_at_the_deadline():
    tape = [*_spoke(2500), _commit(2600, False), _end(2600 + UNANSWERED_MS)]

    assert [anomaly.kind for anomaly in tape_anomalies(tape)] == [TapeAnomalyEnum.CALLER_UNANSWERED]
    assert tape_anomalies([*_spoke(2500), _commit(2600, False), _end(2600 + UNANSWERED_MS - 1)]) == []


def test_two_delivered_replies_to_one_turn_are_a_double_reply():
    tape = [*_spoke(2500), _commit(2600, False), _delivered(3500, "item_1", 1200), _delivered(5000, "item_2", 900)]

    assert [anomaly.kind for anomaly in tape_anomalies([*tape, _end(8000)])] == [TapeAnomalyEnum.DOUBLE_REPLY]


def test_a_reply_the_provider_continued_itself_is_one_reply():
    continued = {"kind": "stage", "at_ms": 4800, "caller_turn": 1, "stage": TurnStageEnum.PROVIDER_CONTINUED.value}
    tape = [*_spoke(2500), _commit(2600, False), _delivered(3500, "item_1", 1200), continued]

    assert tape_anomalies([*tape, _delivered(5000, "item_2", 900), _end(8000)]) == []
    doubled = [*tape, _delivered(5000, "item_2", 900), _delivered(6500, "item_3", 900), _end(9000)]
    assert [anomaly.kind for anomaly in tape_anomalies(doubled)] == [TapeAnomalyEnum.DOUBLE_REPLY]


def test_a_provider_reply_heard_after_our_answer_began_is_a_double_reply():
    ours = {"kind": "stage", "at_ms": 3200, "caller_turn": 1, "stage": TurnStageEnum.RESCUE_PLAYBACK.value}
    tape = [*_spoke(2500), _commit(2600, False)]

    doubled = [*tape, ours, _delivered(4000, "item_1", 900), _end(8000)]
    assert [anomaly.kind for anomaly in tape_anomalies(doubled)] == [TapeAnomalyEnum.DOUBLE_REPLY]
    corrected = [*tape, _delivered(3000, "item_1", 900), ours, _end(8000)]
    assert tape_anomalies(corrected) == []


def test_speech_that_never_committed_and_met_silence_is_unanswered():
    tape = [*_spoke(2500), _end(2500 + UNANSWERED_MS)]

    assert [anomaly.kind for anomaly in tape_anomalies(tape)] == [TapeAnomalyEnum.CALLER_UNANSWERED]


def test_the_tape_detector_finds_what_the_simulator_knows_happened():
    misses = []
    for leg in LEGS:
        for seed in CROSS_CHECK_SEEDS:
            outcome = simulate(seed, leg, False)
            truth = {violation.kind for violation in outcome.violations}
            found = {anomaly.kind.value for anomaly in tape_anomalies(outcome.tape)}
            if "provisional_turn_unheard" in truth and "provisional_turn_unheard" not in found:
                misses.append((leg, seed, "provisional_turn_unheard"))
            if "ours_over_an_answer" not in truth and bool(truth & TAPE_VISIBLE_DOUBLES) != ("double_reply" in found):
                misses.append((leg, seed, "double_reply"))
            unheard = "unheard_caller" in truth
            if unheard and not found & {"caller_unanswered", "provisional_turn_unheard"}:
                misses.append((leg, seed, "caller_unanswered"))
            if not unheard and "caller_unanswered" in found:
                misses.append((leg, seed, "caller_unanswered_without_cause"))

    assert misses == []
