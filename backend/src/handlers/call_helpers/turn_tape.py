from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum

MAX_TAPE_ENTRIES = 3000
AUDIO_DELTA_EVENTS = frozenset({"response.output_audio.delta", "response.audio.delta"})
TEXT_DELTA_EVENTS = frozenset({"response.output_text.delta", "response.text.delta"})
SESSION_EVENTS = frozenset({"session.created", "session.updated"})


class TapeEventEnum(StrEnum):
    SPEECH = "speech"
    EOU = "eou"
    COMMIT = "commit"
    CONFIRM = "confirm"
    REQUEST = "request"
    RESPONSE = "response"
    TRANSCRIPT = "transcript"
    REJECT = "reject"
    STAGE = "stage"
    VAD = "vad"
    PROVIDER = "provider"
    PLAYOUT = "playout"
    PLAYED = "played"
    LINE = "line"
    DELIVERED = "delivered"
    END = "end"


class TurnStageEnum(StrEnum):
    SEARCH_STARTED = "search_started"
    SEARCH_DONE = "search_done"
    GENERATION_DONE = "generation_done"
    FIRST_PART_READY = "first_part_ready"
    FIRST_PART_VERDICT = "first_part_verdict"
    VERDICT_DONE = "verdict_done"
    SYNTHESIS_DONE = "synthesis_done"
    RESCUE_STARTED = "rescue_started"
    RESCUE_PLAYBACK = "rescue_playback"
    FIRST_PART_PLAYBACK = "first_part_playback"
    FIRST_CLIP_DRAINED = "first_clip_drained"
    ANSWER_CONTINUED = "answer_continued"
    PROVIDER_CONTINUED = "provider_continued"
    ANNOUNCEMENT_STARTED = "announcement_started"
    ANNOUNCEMENT_DONE = "announcement_done"
    SWAP_DONE = "swap_done"
    DESTINATION_PREPARED = "destination_prepared"
    DESTINATION_REQUESTED = "destination_requested"


def base64_size(encoded: str) -> int:
    return len(encoded) * 3 // 4 - (len(encoded) - len(encoded.rstrip("=")))


@dataclass(slots=True)
class TurnTape:
    entries: deque[dict] = field(default_factory=lambda: deque(maxlen=MAX_TAPE_ENTRIES))
    deliveries: dict[str, dict] = field(default_factory=dict)

    def _note(self, kind: TapeEventEnum, at: float, caller_turn: int, fields: dict) -> None:
        self.entries.append({"kind": kind.value, "at_ms": int(at * 1000), "caller_turn": caller_turn, **fields})

    def note_speech(self, at: float, caller_turn: int) -> None:
        self._note(TapeEventEnum.SPEECH, at, caller_turn, {})

    def note_eou(
        self,
        at: float,
        caller_turn: int,
        score_id: int,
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
                "score_id": score_id,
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

    def note_stage(self, at: float, caller_turn: int, stage: TurnStageEnum) -> None:
        self._note(TapeEventEnum.STAGE, at, caller_turn, {"stage": stage.value})

    def note_vad(self, at: float, caller_turn: int, event: str) -> None:
        self._note(TapeEventEnum.VAD, at, caller_turn, {"event": event})

    def note_playout(self, at: float, caller_turn: int, active: bool) -> None:
        self._note(TapeEventEnum.PLAYOUT, at, caller_turn, {"active": active})

    def note_played(self, at: float, caller_turn: int, item_id: str | None, played_ms: int, stopped: bool) -> None:
        self._note(
            TapeEventEnum.PLAYED,
            at,
            caller_turn,
            {"item_id": item_id, "played_ms": played_ms, "stopped": stopped},
        )

    def note_delivered(self, at: float, caller_turn: int, item_id: str | None, audio_ms: int) -> None:
        if item_id is None:
            return
        entry = self.deliveries.get(item_id)
        if entry is None:
            self._note(
                TapeEventEnum.DELIVERED,
                at,
                caller_turn,
                {"item_id": item_id, "audio_ms": 0, "until_ms": int(at * 1000)},
            )
            entry = self.deliveries[item_id] = self.entries[-1]
        entry["audio_ms"] += audio_ms
        entry["until_ms"] = int(at * 1000)

    def note_end(self, at: float, caller_turn: int, reason: str) -> None:
        self._note(TapeEventEnum.END, at, caller_turn, {"reason": reason})

    def note_line(self, at: float, caller_turn: int, text: str, duration_ms: int, words: list[list]) -> None:
        self._note(TapeEventEnum.LINE, at, caller_turn, {"text": text, "duration_ms": duration_ms, "words": words})

    def note_provider(self, at: float, caller_turn: int, event: dict) -> None:
        kind = event.get("type")
        if kind in AUDIO_DELTA_EVENTS or kind in TEXT_DELTA_EVENTS:
            self._note_delta(at, caller_turn, event)
            return
        self._note(
            TapeEventEnum.PROVIDER,
            at,
            caller_turn,
            {"event": {"type": kind} if kind in SESSION_EVENTS else event},
        )

    def _note_delta(self, at: float, caller_turn: int, event: dict) -> None:
        delta = event.get("delta") or ""
        audio = event.get("type") in AUDIO_DELTA_EVENTS
        last = self.entries[-1] if self.entries else None
        if (
            last is not None
            and last["kind"] == TapeEventEnum.PROVIDER.value
            and all(last["event"].get(key) == event.get(key) for key in ("type", "item_id", "response_id"))
        ):
            if audio:
                last["event"]["bytes"] += base64_size(delta)
            else:
                last["event"]["delta"] += delta
            last["until_ms"] = int(at * 1000)
            return
        compact = {key: value for key, value in event.items() if key != "delta"}
        compact |= {"bytes": base64_size(delta)} if audio else {"delta": delta}
        self._note(TapeEventEnum.PROVIDER, at, caller_turn, {"event": compact, "until_ms": int(at * 1000)})

    def to_list(self) -> list[dict]:
        return list(self.entries)

    def stages(self) -> list[dict]:
        return [entry for entry in self.entries if entry["kind"] == TapeEventEnum.STAGE.value]


UNANSWERED_TURN_SECONDS = 10.0
OUR_ANSWER_STAGES = frozenset({TurnStageEnum.RESCUE_PLAYBACK.value, TurnStageEnum.FIRST_PART_PLAYBACK.value})
SLOW_REPLY_SECONDS = 3.0
AUDIBLE_REPLY_MS = 200


class TapeAnomalyEnum(StrEnum):
    PROVISIONAL_TURN_UNHEARD = "provisional_turn_unheard"
    CALLER_UNANSWERED = "caller_unanswered"
    SLOW_REPLY = "slow_reply"
    DOUBLE_REPLY = "double_reply"
    REJECTED_TRANSCRIPT = "rejected_transcript"


@dataclass(frozen=True, slots=True)
class TapeAnomaly:
    kind: TapeAnomalyEnum
    at_ms: int
    caller_turn: int
    detail: str


def tape_anomalies(entries: list[dict]) -> list[TapeAnomaly]:
    ordered = sorted(entries, key=lambda entry: entry["at_ms"])
    if not ordered:
        return []
    end_ms = next(
        (entry["at_ms"] for entry in reversed(ordered) if entry["kind"] == TapeEventEnum.END.value),
        ordered[-1]["at_ms"],
    )
    onsets = [
        entry["at_ms"]
        for entry in ordered
        if entry["kind"] == TapeEventEnum.VAD.value and entry["event"] == "speech_started"
    ]
    commits = [entry for entry in ordered if entry["kind"] == TapeEventEnum.COMMIT.value]
    anomalies = [
        TapeAnomaly(TapeAnomalyEnum.REJECTED_TRANSCRIPT, entry["at_ms"], entry["caller_turn"], entry["raw"][:80])
        for entry in ordered
        if entry["kind"] == TapeEventEnum.REJECT.value
    ]
    for index, commit in enumerate(commits):
        at_ms = commit["at_ms"]
        next_onset = next((moment for moment in onsets if moment > at_ms), end_ms)
        if commit["provisional"]:
            if not any(
                entry["kind"]
                in (TapeEventEnum.CONFIRM.value, TapeEventEnum.TRANSCRIPT.value, TapeEventEnum.REQUEST.value)
                for entry in ordered
                if at_ms < entry["at_ms"] <= next_onset
            ):
                waited = (next_onset - at_ms) / 1000
                anomalies.append(
                    TapeAnomaly(
                        TapeAnomalyEnum.PROVISIONAL_TURN_UNHEARD,
                        at_ms,
                        commit["caller_turn"],
                        f"no confirmation, transcript or reply request for {waited:.1f} s",
                    )
                )
            continue
        heard = first_audible_after(ordered, at_ms)
        window_end = min(next_onset, end_ms)
        if heard is None or heard > window_end:
            if (window_end - at_ms) / 1000 >= UNANSWERED_TURN_SECONDS:
                anomalies.append(
                    TapeAnomaly(
                        TapeAnomalyEnum.CALLER_UNANSWERED,
                        at_ms,
                        commit["caller_turn"],
                        f"nothing audible for {(window_end - at_ms) / 1000:.1f} s",
                    )
                )
        elif (heard - at_ms) / 1000 > SLOW_REPLY_SECONDS:
            anomalies.append(
                TapeAnomaly(
                    TapeAnomalyEnum.SLOW_REPLY,
                    at_ms,
                    commit["caller_turn"],
                    f"first audio after {(heard - at_ms) / 1000:.1f} s",
                )
            )
        following = commits[index + 1]["at_ms"] if index + 1 < len(commits) else end_ms + 1
        replies = answered_responses(ordered, at_ms, following)
        ours = our_answer_start(ordered, at_ms, following)
        spoken_over_ours = answered_responses(ordered, ours, following) if ours is not None else set()
        if len(replies) - continued_replies(ordered, at_ms, following) > 1 or spoken_over_ours:
            anomalies.append(
                TapeAnomaly(
                    TapeAnomalyEnum.DOUBLE_REPLY,
                    at_ms,
                    commit["caller_turn"],
                    f"responses {sorted(replies)}",
                ),
            )
    anomalies.extend(uncommitted_speech(ordered, onsets, commits, end_ms))
    return sorted(anomalies, key=lambda anomaly: anomaly.at_ms)


def uncommitted_speech(ordered: list[dict], onsets: list[int], commits: list[dict], end_ms: int) -> list[TapeAnomaly]:
    anomalies = []
    for entry in ordered:
        if entry["kind"] != TapeEventEnum.VAD.value or entry["event"] != "speech_ended":
            continue
        ended = entry["at_ms"]
        began = max((moment for moment in onsets if moment < ended), default=0)
        following = next((moment for moment in onsets if moment > ended), end_ms)
        if any(began <= commit["at_ms"] <= following for commit in commits):
            continue
        answer = first_audio_start_after(ordered, ended)
        window_end = min(following, end_ms)
        if (answer is None or answer > window_end) and (window_end - ended) / 1000 >= UNANSWERED_TURN_SECONDS:
            anomalies.append(
                TapeAnomaly(
                    TapeAnomalyEnum.CALLER_UNANSWERED,
                    ended,
                    entry["caller_turn"],
                    f"speech never committed, nothing new audible for {(window_end - ended) / 1000:.1f} s",
                )
            )
    return anomalies


def first_audio_start_after(ordered: list[dict], at_ms: int) -> int | None:
    for entry in ordered:
        if entry["at_ms"] <= at_ms:
            continue
        if entry["kind"] == TapeEventEnum.PLAYOUT.value and entry["active"]:
            return entry["at_ms"]
        if entry["kind"] in (TapeEventEnum.LINE.value, TapeEventEnum.DELIVERED.value):
            return entry["at_ms"]
    return None


def first_audible_after(ordered: list[dict], at_ms: int) -> int | None:
    playing = False
    for entry in ordered:
        if entry["kind"] == TapeEventEnum.PLAYOUT.value:
            if entry["at_ms"] > at_ms and entry["active"]:
                return entry["at_ms"]
            if entry["at_ms"] <= at_ms:
                playing = entry["active"]
            elif playing and not entry["active"]:
                return at_ms
        elif entry["kind"] in (TapeEventEnum.LINE.value, TapeEventEnum.DELIVERED.value) and entry["at_ms"] > at_ms:
            return entry["at_ms"]
    return None


def our_answer_start(ordered: list[dict], since_ms: int, until_ms: int) -> int | None:
    return next(
        (
            entry["at_ms"]
            for entry in ordered
            if entry["kind"] == TapeEventEnum.STAGE.value
            and entry["stage"] in OUR_ANSWER_STAGES
            and since_ms < entry["at_ms"] < until_ms
        ),
        None,
    )


def continued_replies(ordered: list[dict], since_ms: int, until_ms: int) -> int:
    return sum(
        1
        for entry in ordered
        if entry["kind"] == TapeEventEnum.STAGE.value
        and entry["stage"] == TurnStageEnum.PROVIDER_CONTINUED.value
        and since_ms < entry["at_ms"] < until_ms
    )


def answered_responses(ordered: list[dict], since_ms: int, until_ms: int) -> set[str]:
    audio: dict[str, int] = {}
    for entry in ordered:
        if entry["kind"] == TapeEventEnum.DELIVERED.value and entry["item_id"] and since_ms < entry["at_ms"] < until_ms:
            audio[entry["item_id"]] = audio.get(entry["item_id"], 0) + entry["audio_ms"]
    return {item for item, played_ms in audio.items() if played_ms >= AUDIBLE_REPLY_MS}
