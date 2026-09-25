from pathlib import Path

import orjson
import pytest

from src.handlers.call_helpers.tape_redaction import WORD_RE, normalized, redacted_tape, redacted_text, spoken_words
from tests.handlers._turn_replay import load_tape, replay_tape

SALT = b"fixture"
LIVE_TAPES = sorted(
    path
    for path in (Path(__file__).parent / "fixtures" / "tapes").glob("*.json")
    if not path.name.startswith("anomaly-")
)
DECISION_SHAPE = ("kind", "caller_turn", "reason", "provisional", "ambiguous")


def transcript(raw: str) -> dict:
    return {"kind": "transcript", "at_ms": 1000, "caller_turn": 1, "source": ["item_1", 0], "raw": raw, "delta": raw}


def test_spoken_words_are_replaced_with_same_shaped_words_and_structure_survives():
    entry = transcript("перезвоните на номер восемь ноль ноль, Анна")

    [redacted] = redacted_tape([entry], SALT)

    assert redacted["raw"] != entry["raw"]
    assert [len(word) for word in WORD_RE.findall(redacted["raw"])] == [
        len(word) for word in WORD_RE.findall(entry["raw"])
    ]
    assert " на " in redacted["raw"] and "," in redacted["raw"] and redacted["raw"].split()[-1][0].isupper()
    assert {key: value for key, value in redacted.items() if key not in ("raw", "delta")} == {
        key: value for key, value in entry.items() if key not in ("raw", "delta")
    }


def test_one_word_always_becomes_the_same_word_so_cumulative_transcripts_keep_their_prefixes():
    first, second = redacted_tape([transcript("хочу записаться"), transcript("хочу записаться на субботу")], SALT)

    assert second["raw"].startswith(first["raw"])
    assert redacted_text("Всё", SALT).casefold() == redacted_text("все", SALT).casefold()


def test_tool_arguments_keep_their_json_keys():
    call = {
        "kind": "provider",
        "at_ms": 0,
        "caller_turn": 1,
        "event": {"type": "response.done", "response": {"output": [{"arguments": '{"phone": "восемь девять"}'}]}},
    }

    [redacted] = redacted_tape([call], SALT)

    arguments = orjson.loads(redacted["event"]["response"]["output"][0]["arguments"])
    assert list(arguments) == ["phone"] and arguments["phone"] != "восемь девять"


@pytest.mark.parametrize("path", LIVE_TAPES, ids=lambda path: path.stem)
async def test_a_redacted_live_tape_replays_to_the_same_decisions_and_keeps_no_spoken_word(path):
    tape = load_tape(path)
    redacted = redacted_tape(tape, SALT)

    original, replayed = await replay_tape(tape, "web"), await replay_tape(redacted, "web")

    shape = [[tuple(d.get(key) for key in DECISION_SHAPE) for d in r.decisions()] for r in (original, replayed)]
    assert shape[0] == shape[1]
    secret = {normalized(word) for word in spoken_words(tape) if len(word) >= 3}
    assert {normalized(word) for word in WORD_RE.findall(orjson.dumps(redacted).decode())} & secret == set()
