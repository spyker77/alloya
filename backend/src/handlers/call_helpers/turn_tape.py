from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

MAX_TAPE_ENTRIES = 600


class TapeEventEnum(StrEnum):
    SPEECH = "speech"
    EOU = "eou"
    COMMIT = "commit"
    CONFIRM = "confirm"
    REQUEST = "request"
    RESPONSE = "response"
    TRANSCRIPT = "transcript"
    REJECT = "reject"


@dataclass(slots=True)
class TurnTape:
    entries: deque[dict] = field(default_factory=lambda: deque(maxlen=MAX_TAPE_ENTRIES))

    def _note(self, kind: TapeEventEnum, at: float, caller_turn: int, fields: dict) -> None:
        self.entries.append({"kind": kind.value, "at_ms": int(at * 1000), "caller_turn": caller_turn, **fields})

    def note_speech(self, at: float, caller_turn: int) -> None:
        self._note(TapeEventEnum.SPEECH, at, caller_turn, {})

    def note_eou(
        self,
        at: float,
        caller_turn: int,
        rung: int,
        threshold: float,
        probability: float,
        complete: bool,
        scoring_ms: int,
    ) -> None:
        self._note(
            TapeEventEnum.EOU,
            at,
            caller_turn,
            {
                "rung": rung,
                "threshold": threshold,
                "probability": round(probability, 3),
                "complete": complete,
                "scoring_ms": scoring_ms,
            },
        )

    def note_commit(self, at: float, caller_turn: int, reason: str, provisional: bool, vad_closed_at: float) -> None:
        self._note(
            TapeEventEnum.COMMIT,
            at,
            caller_turn,
            {"reason": reason, "provisional": provisional, "vad_closed_at_ms": int(vad_closed_at * 1000)},
        )

    def note_confirm(self, at: float, caller_turn: int, reason: str) -> None:
        self._note(TapeEventEnum.CONFIRM, at, caller_turn, {"reason": reason})

    def note_request(self, at: float, caller_turn: int) -> None:
        self._note(TapeEventEnum.REQUEST, at, caller_turn, {})

    def note_response(self, at: float, caller_turn: int, response_id: str | None) -> None:
        self._note(TapeEventEnum.RESPONSE, at, caller_turn, {"response_id": response_id})

    def note_transcript(
        self,
        at: float,
        caller_turn: int,
        source: tuple[str, int] | None,
        raw: str,
        delta: str,
        ambiguous: bool,
        cumulative_seen: bool,
        consumed_chars: int,
    ) -> None:
        self._note(
            TapeEventEnum.TRANSCRIPT,
            at,
            caller_turn,
            {
                "source": list(source) if source is not None else None,
                "raw": raw,
                "delta": delta,
                "ambiguous": ambiguous,
                "cumulative_seen": cumulative_seen,
                "consumed_chars": consumed_chars,
            },
        )

    def note_reject(self, at: float, caller_turn: int, raw: str) -> None:
        self._note(TapeEventEnum.REJECT, at, caller_turn, {"raw": raw})

    def to_list(self) -> list[dict]:
        return list(self.entries)
