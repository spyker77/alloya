import argparse
import asyncio
import hashlib
from pathlib import Path

import orjson

from src.handlers.call_helpers.tape_redaction import WORD_RE, normalized, redacted_tape, spoken_words
from src.handlers.call_helpers.turn_tape import TapeEventEnum, tape_anomalies
from tests.handlers._turn_replay import TapeReplay, replay_tape

FIXTURES = Path(__file__).resolve().parents[1] / "handlers" / "call_helpers" / "fixtures" / "tapes"
DECISION_SHAPE = ("kind", "caller_turn", "reason", "provisional", "ambiguous")
LEAK_MIN_LETTERS = 3


def decision_shape(replay: TapeReplay) -> list[tuple]:
    return [tuple(decision.get(key) for key in DECISION_SHAPE) for decision in replay.decisions()]


def leaked_words(original: list[dict], redacted: list[dict]) -> set[str]:
    secret = {normalized(word) for word in spoken_words(original) if len(word) >= LEAK_MIN_LETTERS}
    return {normalized(word) for word in WORD_RE.findall(orjson.dumps(redacted).decode()) if normalized(word) in secret}


def replayed_anomalies(replay: TapeReplay, recorded: list[dict]) -> set[str]:
    ends = [entry for entry in recorded if entry["kind"] == TapeEventEnum.END.value]
    return {anomaly.kind.value for anomaly in tape_anomalies([*replay.handler.tape.to_list(), *ends])}


async def convert(source: Path, leg: str, name: str) -> Path:
    record = orjson.loads(source.read_bytes())
    tape = record["turn_tape"]
    redacted = redacted_tape(tape, hashlib.sha256(source.read_bytes()).digest())
    leaked = leaked_words(tape, redacted)
    if leaked:
        raise SystemExit(f"redaction leaked {len(leaked)} words, e.g. {sorted(leaked)[:3]}; no fixture written")
    original = await replay_tape(tape, leg)
    replayed = await replay_tape(redacted, leg)
    if decision_shape(original) != decision_shape(replayed):
        raise SystemExit("redaction changed the engine's decisions on replay; no fixture written")
    anomalies = sorted(replayed_anomalies(replayed, redacted))
    if not anomalies:
        raise SystemExit("the replay reproduces no anomaly, so there is nothing to guard; no fixture written")
    path = FIXTURES / f"anomaly-{name}.json"
    path.write_bytes(
        orjson.dumps(
            {"leg": leg, "status": "open", "anomalies": anomalies, "turn_tape": redacted}, option=orjson.OPT_INDENT_2
        )
    )
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Turn a recorded call with an anomaly into a redacted replay fixture")
    parser.add_argument("source", type=Path)
    parser.add_argument("--name", required=True)
    parser.add_argument("--leg", choices=("web", "telephony"))
    args = parser.parse_args()
    leg = args.leg or orjson.loads(args.source.read_bytes()).get("leg")
    if leg not in ("web", "telephony"):
        parser.error("the source names no leg; pass --leg")
    path = asyncio.run(convert(args.source, leg, args.name))
    print(f"wrote {path} — an open anomaly the suite now requires to reproduce until it is fixed")


if __name__ == "__main__":
    main()
