import base64
from pathlib import Path

import orjson
import pytest

from src.enums.telephony import SpeakerEnum
from src.handlers.call_helpers.lines import CALLER_REPEAT_LINE, IDLE_REENGAGE_LINE
from src.handlers.call_helpers.turn_tape import TapeEventEnum, tape_anomalies
from tests.handlers._turn_replay import (
    FRAME_SECONDS,
    decisions,
    load_tape,
    native_baseline_tape,
    provider_events,
    replay_tape,
)

QUESTION = "сколько стоит женская стрижка"
GREETING = "Здравствуйте! Чем могу помочь?"
ANSWER = "Женская стрижка стоит полторы тысячи рублей."

LEGS = pytest.mark.parametrize("leg", ["web", "telephony"])


def provider(at_ms: int, event: dict) -> dict:
    return {"kind": "provider", "at_ms": at_ms, "caller_turn": 0, "event": event}


def audio(at_ms: int, until_ms: int, response_id: str, seconds: float) -> dict:
    event = {
        "type": "response.output_audio.delta",
        "item_id": f"item_{response_id}",
        "response_id": response_id,
        "bytes": int(24000 * 2 * seconds),
    }
    return {**provider(at_ms, event), "until_ms": until_ms}


def spoken(at_ms: int, response_id: str, text: str, seconds: float) -> list[dict]:
    return [
        provider(at_ms, {"type": "response.created", "response": {"id": response_id, "status": "in_progress"}}),
        provider(
            at_ms + 20,
            {"type": "response.output_text.delta", "item_id": f"item_{response_id}", "delta": text},
        ),
        audio(at_ms + 40, at_ms + 240, response_id, seconds),
        provider(at_ms + 260, {"type": "response.output_audio.done", "item_id": f"item_{response_id}"}),
        provider(
            at_ms + 280,
            {
                "type": "response.done",
                "response": {
                    "id": response_id,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "id": f"item_{response_id}",
                            "role": "assistant",
                            "content": [{"type": "output_audio", "transcript": text}],
                        }
                    ],
                    "usage": {},
                },
            },
        ),
    ]


def vad(at_ms: int, event: str) -> dict:
    return {"kind": "vad", "at_ms": at_ms, "caller_turn": 0, "event": event}


def playout(at_ms: int, active: bool) -> dict:
    return {"kind": "playout", "at_ms": at_ms, "caller_turn": 0, "active": active}


def score(at_ms: int, score_id: int, threshold: float, probability: float) -> dict:
    return {
        "kind": "eou",
        "at_ms": at_ms,
        "caller_turn": 1,
        "score_id": score_id,
        "rung": 0,
        "threshold": threshold,
        "probability": probability,
        "complete": probability >= threshold,
        "scoring_ms": 90,
    }


def one_question_call() -> list[dict]:
    return [
        provider(0, {"type": "session.created"}),
        provider(50, {"type": "session.updated"}),
        *spoken(300, "resp_greeting", GREETING, 2.0),
        playout(400, True),
        playout(2400, False),
        vad(4000, "speech_started"),
        vad(5600, "silence_started"),
        vad(5900, "speech_ended"),
        score(6000, 1, 0.97, 0.99),
        {
            **provider(
                6300,
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "item_id": "item_heard_1",
                    "content_index": 0,
                    "transcript": QUESTION,
                },
            )
        },
        *spoken(6350, "resp_answer", ANSWER, 3.0),
        playout(6450, True),
        playout(9450, False),
    ]


def test_coalesced_audio_is_replayed_as_paced_chunks_of_the_recorded_size():
    entry = audio(1000, 1300, "resp_1", 1.0)

    events = provider_events(entry)

    assert [at for at, _ in events] == [1.0, 1.1, 1.2]
    assert sum(len(base64.b64decode(event["delta"])) for _, event in events) == 48000
    assert all("bytes" not in event for _, event in events)


def test_baseline_starts_retain_captured_authority_without_mutating_the_saved_tape():
    baseline = {
        **provider(1000, {"type": "response.created", "response": {"id": "resp_captured"}}),
        "generation": 4,
        "caller_turn": 2,
    }
    explicit = {
        **baseline,
        "event": {
            "type": "response.created",
            "response": {"id": "resp_stale", "origin": {"generation": 1, "caller_turn": 0}},
        },
    }

    _, normalized = provider_events(baseline)[0]
    _, stale = provider_events(explicit)[0]

    assert normalized["response"]["origin"] == {"generation": 4, "caller_turn": 2}
    assert stale["response"]["origin"] == {"generation": 1, "caller_turn": 0}
    assert "origin" not in baseline["event"]["response"]


@LEGS
async def test_a_replayed_question_is_committed_heard_and_answered(leg):
    replay = await replay_tape(one_question_call(), leg)

    kinds = [entry["kind"] for entry in replay.decisions()]
    assert kinds.count("commit") == 1
    assert "request" in kinds
    assert replay.said(SpeakerEnum.CALLER) == [QUESTION]
    assert [event["type"] for event in replay.socket.sent].count("input_audio_buffer.commit") == 1
    assert replay.socket.appended > 0
    assert replay.scores.unmatched == []
    assert not replay.scores.entries


@LEGS
async def test_replaying_a_replayed_tape_reproduces_every_decision(leg):
    first = await replay_tape(one_question_call(), leg)
    recorded = first.handler.tape.to_list()

    second = await replay_tape(recorded, leg)

    assert second.decisions() == decisions(recorded)
    assert second.socket.sent == first.socket.sent
    assert second.lines.unrecorded == []


@LEGS
async def test_a_silent_caller_is_checked_on_at_the_recorded_times(leg):
    tape = one_question_call()[:9]

    replay = await replay_tape([*tape, vad(40000, "speech_started"), vad(40400, "speech_ended")], leg)

    assert any(IDLE_REENGAGE_LINE in line for line in replay.said(SpeakerEnum.ASSISTANT))


LIVE_TAPES = Path(__file__).parent / "fixtures" / "tapes"
FRAME_MS = FRAME_SECONDS * 1000
CALLBACK_REQUEST = (
    "перезвоните мне пожалуйста на другой номер как можно скорее номер восемь ноль ноль ноль "
    "девятьсот пятьдесят три ноль ноль девяносто восемь"
)
ANY_TIME = "мне будет удобно принять звонок в любое время"


async def test_the_live_breath_that_outran_its_words_is_never_asked_to_repeat():
    replay = await replay_tape(native_baseline_tape(load_tape(LIVE_TAPES / "a0e44889.json")), "web")

    commits = [
        (entry["caller_turn"], entry["provisional"]) for entry in replay.decisions() if entry["kind"] == "commit"
    ]
    assert [provisional for _, provisional in commits] == [False, False, False]
    assert replay.scores.unmatched == []
    assert not replay.scores.entries
    assert "reject" not in [entry["kind"] for entry in replay.decisions()]
    assert CALLER_REPEAT_LINE not in replay.lines.unrecorded
    assert replay.said(SpeakerEnum.CALLER) == [CALLBACK_REQUEST, ANY_TIME]


async def test_a_live_call_replays_to_the_decisions_it_made(monkeypatch):
    tape = native_baseline_tape(load_tape(LIVE_TAPES / "live-9369efdf.json"))
    captured_lines = [entry for entry in tape if entry["kind"] == TapeEventEnum.LINE.value]
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.PROVIDER_STALLED_LINE", captured_lines[-1]["text"])

    replay = await replay_tape(tape, "web")

    assert replay.decisions() == decisions(tape)
    assert replay.scores.unmatched == []
    assert not replay.scores.entries
    assert replay.lines.unrecorded == []
    recorded = [entry["at_ms"] for entry in tape if entry["kind"] == "commit"]
    replayed = [entry["at_ms"] for entry in replay.handler.tape.to_list() if entry["kind"] == "commit"]
    assert len(replayed) == len(recorded) == 3
    assert all(abs(after - before) <= FRAME_MS for before, after in zip(recorded, replayed, strict=True))


ANOMALY_TAPES = sorted(LIVE_TAPES.glob("anomaly-*.json"))


@pytest.mark.parametrize("path", ANOMALY_TAPES, ids=lambda path: path.stem)
async def test_a_recorded_anomaly_reproduces_until_it_is_marked_fixed_and_never_returns(path):
    recorded = orjson.loads(path.read_bytes())
    ends = [entry for entry in recorded["turn_tape"] if entry["kind"] == TapeEventEnum.END.value]

    replay = await replay_tape(recorded["turn_tape"], recorded["leg"])

    found = {anomaly.kind.value for anomaly in tape_anomalies([*replay.handler.tape.to_list(), *ends])}
    expected = set(recorded["anomalies"])
    assert expected <= found if recorded["status"] == "open" else not expected & found
