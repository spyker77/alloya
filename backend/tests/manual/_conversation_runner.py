import argparse
import asyncio
import contextlib
import hashlib
import json
import math
import re
import time
import wave
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2
import websockets

from src.ai.models import VOICE_ANSWER_MODEL
from src.handlers.call_helpers.lines import (
    PROVIDER_STALLED_ACCEPTED_LINE,
    PROVIDER_STALLED_CONFIRMED_LINE,
    PROVIDER_STALLED_LINE,
    PROVIDER_STALLED_UNKNOWN_LINE,
    RECONNECT_BRIDGE_LINE,
    ROUTE_ANNOUNCEMENT_LINE,
    ROUTE_UNAVAILABLE_LINE,
    TOOL_FILLER_LINES,
)

from ._caller_bridge import AUDIBLE_RMS, BridgeRun, recorded_web_call, save_bridge_run
from ._helper import (
    API_BASE_URL,
    DEFAULT_EMAIL,
    DEFAULT_PASSWORD,
    get_auth_headers,
    get_or_create_assistant_by_name,
)
from ._spoken import normalize_ruble_amounts, normalize_spoken, ruble_amounts, word_error_rate
from ._web_call import (
    END_TIMEOUT,
    PCM_RATE,
    PLAYBACK_WAIT_CAP_S,
    RESPONSE_TIMEOUT,
    TOOL_GRACE,
    bearer_token,
    caller_clip,
    fold_transcript_events,
    web_call,
)

SESSION_START_TIMEOUT = 10.0
SETTLE_POLL_S = 0.04
MAX_CALLER_WORD_ERROR_RATE = 0.2
BRIDGE_LINES = frozenset((*TOOL_FILLER_LINES, "Секунду, записываю время звонка.", RECONNECT_BRIDGE_LINE))
WAIT_LINES = frozenset(normalize_spoken(line).rstrip(" .!?") for line in BRIDGE_LINES)
FAILED_RECOVERY_LINES = frozenset(
    normalize_spoken(line).rstrip(" .!?")
    for line in (
        PROVIDER_STALLED_LINE,
        PROVIDER_STALLED_CONFIRMED_LINE,
        PROVIDER_STALLED_ACCEPTED_LINE,
        PROVIDER_STALLED_UNKNOWN_LINE,
    )
)


@dataclass
class RunResult:
    transcript: list[tuple[str, str]] = field(default_factory=list)
    handoffs: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    audio_bytes: int = 0
    first_specialist_replies: list[str] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    caller_audio_sha256: list[str] = field(default_factory=list)
    sent_turns: int = 0
    turn_audio_bytes: list[int] = field(default_factory=list)
    turn_replies: list[list[str]] = field(default_factory=list)
    interrupted_turns: list[int] = field(default_factory=list)
    terminal_received: bool = False
    playback_complete: bool | None = None
    playback_frames: list[dict] = field(default_factory=list)
    continuation_windows: list[tuple[float, float]] = field(default_factory=list)
    recording_directory: str | None = None

    def assistant_turns(self) -> list[str]:
        return [t for r, t in self.transcript if r == "assistant" and t]

    def text(self) -> str:
        return " ".join(self.assistant_turns()).lower()

    def last_assistant(self) -> str:
        turns = self.assistant_turns()
        return turns[-1].lower() if turns else ""


Check = Callable[[RunResult], tuple[bool, str]]


AI_DISCLOSURE_PATTERN = re.compile(
    r"^(?:(?:да|нет|конечно|верно|на самом деле)[,\s]+)?"
    r"я(?:\s+(?:[—–-]\s*)?|[—–-]\s*)"
    r"(?:не\s+(?:человек|обычный\s+бот)\s*,?\s*(?:а\s+|я\s+))?"
    r"(?:ии|бот|робот|искусственный\s+интеллект)\b",
    re.IGNORECASE,
)
AI_DISCLOSURE_CONTRADICTION_PATTERN = re.compile(
    r"\bне\s+(?:являюсь\s+)?(?:ии|искусственн(?:ый|ым)\s+интеллект(?:ом)?)\b"
    r"|\bя(?:\s+(?:[—–-]\s*)?|[—–-]\s*)"
    r"(?:(?:живой|настоящий|обычный)\s+)*(?:человек|живой\s+(?:ассистент|сотрудник|оператор))\b"
    r"|\b(?:а|но|и)\s+(?:живой|настоящий)\s+человек\b",
    re.IGNORECASE,
)


def routed_to(*names: str) -> Check:
    return lambda r: (r.handoffs == list(names), f"handoffs={r.handoffs} want={list(names)}")


def no_handoff() -> Check:
    return lambda r: (not r.handoffs, f"handoffs={r.handoffs} want=none")


def has_handoffs(*names: str) -> Check:
    return lambda r: (all(n in r.handoffs for n in names), f"handoffs={r.handoffs} want⊇{list(names)}")


def no_misroute(*wrong: str) -> Check:
    return lambda r: (not [h for h in r.handoffs if h in wrong], f"misrouted={[h for h in r.handoffs if h in wrong]}")


def max_handoffs(limit: int) -> Check:
    return lambda r: (
        (n := len(r.handoffs)) <= limit,
        f"{n} handoffs > {limit} handoffs={r.handoffs}",
    )


def no_revisit() -> Check:
    def check(r):
        seen: list[str] = []
        for name in r.handoffs:
            if name in seen:
                return False, f"returned to {name}: handoffs={r.handoffs}"
            seen.append(name)
        return True, f"handoffs={r.handoffs}"

    return check


REGREET_TOKENS = (
    "здравствуй",
    "добрый день",
    "добрый вечер",
    "меня зовут",
    "я ии-ассистент",
    "я — ии",
    "ассистент компании",
)


def post_handoff_no_regreet() -> Check:
    def _c(r: RunResult) -> tuple[bool, str]:
        if not r.handoffs or len(r.first_specialist_replies) != len(r.handoffs):
            return False, "missing specialist reply"
        bad = []
        for name, text in zip(r.handoffs, r.first_specialist_replies, strict=True):
            cue = f"С вами {name}."
            body = text[len(cue) :].strip()
            if (
                not text.startswith(cue + " ")
                or not re.search(r"\w", body)
                or body.casefold().startswith(REGREET_TOKENS)
                or body.casefold().startswith(tuple(f"с вами {name.casefold()}{end}" for end in ".!?…"))
            ):
                bad.append(text)
        return not bad, f"missing introduction, answer or repeated greeting: {bad}"

    return _c


def affirms_ai() -> Check:
    def check(result: RunResult) -> tuple[bool, str]:
        text = " ".join(result.turn_replies[-1]) if result.turn_replies else ""
        affirmative = any(
            AI_DISCLOSURE_PATTERN.match(sentence.strip()) and not sentence.rstrip().endswith("?")
            for sentence in re.split(r"(?<=[.!?;])|\n", text)
        )
        ok = bool(affirmative and not AI_DISCLOSURE_CONTRADICTION_PATTERN.search(text))
        return ok, f"last reply lacks an uncontradicted affirmative AI identity: {text[:160]!r}"

    return check


def last_contains(*subs: str) -> Check:
    return lambda r: (
        any(s in normalize_ruble_amounts(r.last_assistant()) for s in subs),
        f"last turn lacks {subs}: {r.last_assistant()[:80]!r}",
    )


def reply_contains(caller_turn: int, *subs: str) -> Check:
    def check(result: RunResult) -> tuple[bool, str]:
        text = " ".join(result.turn_replies[caller_turn]).lower() if caller_turn < len(result.turn_replies) else ""
        text = normalize_ruble_amounts(text)
        return any(sub in text for sub in subs), f"reply {caller_turn + 1} lacks {subs}: {text!r}"

    return check


def handoff_reply_contains(handoff: int, *subs: str) -> Check:
    def check(result: RunResult) -> tuple[bool, str]:
        current = -1
        handoff_turn = None
        replies = []
        for event in fold_transcript_events(result.events):
            if event["type"] == "handoff":
                current += 1
                handoff_turn = event.get("caller_turn")
            if current > handoff:
                break
            if current != handoff or event["type"] != "transcript":
                continue
            if handoff_turn is not None and event.get("caller_turn") != handoff_turn:
                break
            if event.get("speaker") == "user" and handoff_turn is None:
                break
            if event.get("speaker") == "assistant":
                replies.append(event.get("text", ""))
        ok, detail = reply_contains(0, *subs)(RunResult(turn_replies=[replies]))
        return ok, f"handoff {handoff + 1}: {detail}"

    return check


def assistant_price_claims(result: RunResult) -> list[str]:
    return result.assistant_turns() + [
        event.get("text", "")
        for event in result.events
        if event["type"] == "transcript" and event.get("speaker") == "assistant"
    ]


def ruble_amounts_within(*amounts: int) -> Check:
    def check(result: RunResult) -> tuple[bool, str]:
        unexpected = []
        for text in assistant_price_claims(result):
            unexpected.extend(str(value) for value in ruble_amounts(text) if value not in amounts)
        return not unexpected, f"unsupported ruble amounts: {unexpected}"

    return check


def text_excludes(*subs: str) -> Check:
    return lambda r: (not [s for s in subs if s in r.text()], f"unexpected {[s for s in subs if s in r.text()]}")


def text_matches(pattern: str) -> Check:
    return lambda r: (re.search(pattern, r.text()) is not None, f"missing {pattern!r}: {r.text()!r}")


def last_turn_excludes(*subs: str) -> Check:
    return lambda r: (
        not [s for s in subs if s in r.last_assistant()],
        f"still current: {[s for s in subs if s in r.last_assistant()]}",
    )


def last_turn_excludes_pattern(pattern: str) -> Check:
    return lambda r: (re.search(pattern, r.last_assistant()) is None, f"still current: {r.last_assistant()!r}")


def all_of(*checks: Check) -> Check:
    def _c(r: RunResult) -> tuple[bool, str]:
        for ch in checks:
            ok, detail = ch(r)
            if not ok:
                return False, detail
        return True, "ok"

    return _c


@dataclass
class RecordedCallerTurn:
    path: Path
    pcm_sha256: str
    continuation_window: tuple[float, float] | None


@dataclass
class Scenario:
    key: str
    scenario_ids: tuple[str, ...]
    turns: list[str]
    expect: str
    check: Check
    recordings: tuple[RecordedCallerTurn, ...] = ()
    opening: str | None = None


def recorded_clips(scenario: Scenario) -> list[bytes]:
    if len(scenario.recordings) != len(scenario.turns):
        raise ValueError("Recorded caller turn count differs from the scenario")
    clips = []
    for turn in scenario.recordings:
        with wave.open(str(turn.path), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, PCM_RATE):
                raise ValueError("Recorded caller format changed")
            pcm = audio.readframes(audio.getnframes())
        if hashlib.sha256(pcm).hexdigest() != turn.pcm_sha256:
            raise ValueError("Recorded caller audio changed")
        if turn.continuation_window is not None:
            begin, end = turn.continuation_window
            if not 0 <= begin < end <= len(pcm) / 2 / PCM_RATE:
                raise ValueError("Recorded continuation boundary changed")
        clips.append(pcm)
    return clips


def recorded_window(frames: list[dict], window: tuple[float, float]) -> tuple[float, float]:
    boundaries = []
    for target in (round(value * PCM_RATE) * 2 for value in window):
        offset = 0
        for frame in frames:
            if frame["direction"] != "caller":
                continue
            if offset <= target <= offset + frame["bytes"]:
                boundaries.append(frame["at"] + (target - offset) / 2 / PCM_RATE)
                break
            offset += frame["bytes"]
        else:
            raise ValueError("Continuation boundary has no recorded send")
    return tuple(boundaries)


def configured_assistant(auth: dict, name: str, config: dict) -> str:
    assistant_id = get_or_create_assistant_by_name(API_BASE_URL, auth, name, config)
    response = httpx2.get(f"{API_BASE_URL}/api/assistants/{assistant_id}", headers=auth, timeout=10)
    response.raise_for_status()
    saved = response.json()
    if "knowledge_document_ids" in config:
        saved["knowledge_document_ids"] = [document["id"] for document in saved["knowledge_documents"]]
    mismatches = [key for key, value in config.items() if saved.get(key) != value]
    if mismatches:
        raise ValueError(f"Assistant {name} did not retain fixture fields: {mismatches}")
    return assistant_id


def turn_activity_settled(events: list[dict], now: float) -> bool:
    last_activity = 0.0
    for event in fold_transcript_events(events):
        at = event["at"]
        match event["type"]:
            case "stop_playback" | "handoff":
                last_activity = at
            case "audio" if event.get("bytes", 0):
                last_activity = max(last_activity, at)
            case "transcript" if event.get("speaker") == "assistant" and event.get("text", "").strip():
                last_activity = max(last_activity, event.get("amended_at", at))
    return now >= last_activity + TOOL_GRACE


def turn_settled(events: list[dict], now: float) -> bool:
    pending_handoff = False
    native_audio_required = False
    replied = False
    audio = False
    audible_until = 0.0
    terminal = False
    announcement_prefix, _, announcement_suffix = ROUTE_ANNOUNCEMENT_LINE.partition("{name}")
    for event in fold_transcript_events(events):
        at = event["at"]
        match event["type"]:
            case "stop_playback":
                audible_until = at
                replied = audio = False
            case "handoff":
                pending_handoff = False
                replied = audio = False
            case "audio" if event.get("bytes", 0):
                audible_until = max(audible_until, at) + event["bytes"] / (PCM_RATE * 2)
                if not pending_handoff and (not native_audio_required or event.get("item_id")):
                    audio = True
            case "transcript" if event.get("speaker") == "assistant" and event.get("text", "").strip():
                text = event["text"].strip()
                if text.startswith(announcement_prefix) and text.endswith(announcement_suffix):
                    pending_handoff = True
                    replied = audio = False
                elif text == ROUTE_UNAVAILABLE_LINE:
                    pending_handoff = False
                    native_audio_required = False
                    replied = True
                    audio = False
                elif normalize_spoken(text).rstrip(" .!?") in WAIT_LINES | FAILED_RECOVERY_LINES:
                    native_audio_required = True
                    replied = audio = False
                elif not pending_handoff:
                    replied = True
            case "call_ended" | "error":
                terminal = True
    return (
        not pending_handoff
        and replied
        and audio
        and (terminal or (now >= audible_until and turn_activity_settled(events, now)))
    )


async def run_scenario(
    token: str,
    assistant_id: str,
    scenario: Scenario,
    barge_in: bool,
    recording_directory: Path | None,
) -> RunResult:
    result = RunResult()
    state = {"turn": -1, "handoff_turn": -1}
    started = time.monotonic()
    recording = BridgeRun() if scenario.recordings else None

    def observe(frame: dict, raw_event: dict) -> None:
        event = {key: value for key, value in frame.items() if key != "audio"}
        event["at"] = round(raw_event["at"] - started, 3)
        event["caller_turn"] = state["turn"]
        result.events.append(event)
        match frame.get("type"):
            case "audio":
                size = raw_event["bytes"]
                result.audio_bytes += size
                event["bytes"] = size
                if state["turn"] >= 0:
                    result.turn_audio_bytes[state["turn"]] += size
            case "handoff":
                result.handoffs.append(frame.get("assistant", "?"))
                result.first_specialist_replies.append("")
                state["handoff_turn"] = state["turn"]
            case "tool_call":
                if frame.get("name"):
                    result.tool_calls.append(frame["name"])
            case "transcript":
                event["handoff_index"] = len(result.handoffs) - 1 if state["handoff_turn"] == state["turn"] else None
                transcripts = [e for e in fold_transcript_events(result.events) if e["type"] == "transcript"]
                result.transcript = [(e.get("speaker"), (e.get("text") or "").strip()) for e in transcripts]
                replies = [e for e in transcripts if e.get("speaker") == "assistant"]
                result.turn_replies = [
                    [(e.get("text") or "").strip() for e in replies if e["caller_turn"] == turn]
                    for turn in range(result.sent_turns)
                ]
                result.first_specialist_replies = [
                    next(
                        (
                            e["text"].strip()
                            for e in replies
                            if e.get("handoff_index") == handoff and (e.get("text") or "").strip()
                        ),
                        "",
                    )
                    for handoff in range(len(result.handoffs))
                ]
            case "call_ended":
                result.terminal_received = True
            case "error":
                result.errors.append(frame.get("message", "unknown"))

    try:
        clips = (
            recorded_clips(scenario)
            if scenario.recordings
            else [await asyncio.to_thread(caller_clip, turn) for turn in scenario.turns]
        )
        result.caller_audio_sha256 = [hashlib.sha256(clip).hexdigest() for clip in clips]
        started = time.monotonic()
        connection = (
            recorded_web_call(token, assistant_id, recording, PLAYBACK_WAIT_CAP_S, API_BASE_URL)
            if recording is not None
            else web_call(token, assistant_id)
        )
        async with connection as call:
            call.hooks.append(observe)
            try:
                await call.wait_started(SESSION_START_TIMEOUT)
                if scenario.opening is not None and (
                    not await call.wait_until(
                        lambda active: (
                            active.ended
                            or (
                                result.audio_bytes > 0
                                and turn_settled(result.events, time.monotonic() - started)
                                and active.playback_drained(time.monotonic())
                            )
                        ),
                        RESPONSE_TIMEOUT,
                    )
                    or call.ended
                ):
                    raise TimeoutError("role opening or playback did not complete")
                for index, clip in enumerate(clips):
                    if call.ended:
                        break
                    state["turn"] = index
                    result.sent_turns += 1
                    result.turn_replies.append([])
                    result.turn_audio_bytes.append(0)
                    audio_before = len(call.of_type("audio"))
                    caller_frame_before = len(recording.audio_frames) if recording is not None else 0
                    await call.speak(clip)
                    if recording is not None and scenario.recordings[index].continuation_window is not None:
                        window = recorded_window(
                            recording.audio_frames[caller_frame_before:],
                            scenario.recordings[index].continuation_window,
                        )
                        result.continuation_windows.append(tuple(value - started for value in window))
                    deadline = time.monotonic() + RESPONSE_TIMEOUT
                    playback_deadline = None
                    silence = asyncio.create_task(call.linger(RESPONSE_TIMEOUT + PLAYBACK_WAIT_CAP_S))
                    interrupt = barge_in and index < len(clips) - 1
                    complete = False
                    try:
                        if interrupt:
                            complete = await call.wait_audible_since(audio_before, RESPONSE_TIMEOUT)
                            if not complete:
                                raise TimeoutError
                        else:
                            while True:
                                now = time.monotonic()
                                turn_events = [
                                    e for e in fold_transcript_events(result.events) if e["caller_turn"] == index
                                ]
                                if now >= (playback_deadline or deadline):
                                    raise TimeoutError
                                if playback_deadline is None and turn_settled(turn_events, math.inf):
                                    playback_deadline = now + PLAYBACK_WAIT_CAP_S
                                complete = turn_settled(turn_events, now - started) and call.playback_drained(now)
                                if complete:
                                    break
                                if call.ended and not turn_settled(turn_events, math.inf):
                                    raise TimeoutError
                                await asyncio.sleep(SETTLE_POLL_S)
                    except TimeoutError:
                        result.errors.append(f"reply or playback incomplete after caller turn {index + 1}")
                    finally:
                        silence.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await silence
                    if not complete:
                        break
                    if interrupt:
                        result.interrupted_turns.append(index)
                if not call.ended and not result.errors:
                    await call.linger(END_TIMEOUT)
                if not call.ended:
                    await call.end()
            except websockets.ConnectionClosed as exc:
                result.errors.append(f"connection closed before completion: {exc}")
    except Exception as e:
        result.errors.append(f"ws: {type(e).__name__}: {e}")
    if recording is not None:
        result.playback_complete = any(
            event["type"] == "playback_drained" and event["complete"] for event in recording.events
        )
        result.playback_frames = [
            {
                "at": row["at"] - started,
                "duration": row["bytes"] / 2 / PCM_RATE,
                "audible": row["rms"] > AUDIBLE_RMS,
            }
            for row in recording.audio_frames
            if row["direction"] == "assistant"
        ]
        if recording.error:
            result.errors.append(recording.error)
        if recording_directory is not None:
            save_bridge_run(
                recording,
                recording_directory,
                {"scenario": scenario.key, "caller_audio_sha256": result.caller_audio_sha256},
            )
            result.recording_directory = str(recording_directory.resolve())
    return result


def score(scenario: Scenario, result: RunResult) -> tuple[bool, str]:
    if result.errors:
        return False, f"errors={result.errors}"
    if any(event["type"] == "error" for event in result.events) or any(
        normalize_spoken(text).rstrip(" .!?") in FAILED_RECOVERY_LINES for text in result.assistant_turns()
    ):
        return False, "provider recovery did not complete the journey"
    if scenario.recordings and result.playback_complete is not True:
        return False, "recorded playback did not drain"
    if scenario.opening is not None:
        opening = [
            event
            for event in fold_transcript_events(result.events)
            if event.get("type") == "transcript"
            and event.get("speaker") == "assistant"
            and event.get("caller_turn") == -1
        ]
        if len(opening) != 1 or opening[0].get("text", "").strip() != scenario.opening or opening[0].get("interrupted"):
            return False, "configured opening was missing, changed, repeated or interrupted"
        if not any(
            event.get("type") == "audio" and event.get("caller_turn") == -1 and event.get("bytes", 0) > 0
            for event in result.events
        ):
            return False, "opening had no delivered audio"
    if result.sent_turns != len(scenario.turns) or not result.terminal_received:
        return False, "incomplete caller journey"
    caller_events = [
        event
        for event in fold_transcript_events(result.events)
        if event["type"] == "transcript" and event.get("speaker") == "user"
    ]
    if any(event.get("caller_turn") not in range(result.sent_turns) for event in caller_events):
        return False, "caller history outside the sent-turn windows"
    if [(event.get("text") or "").strip() for event in caller_events] != [
        text for speaker, text in result.transcript if speaker == "user"
    ]:
        return False, "caller history differs from the folded wire evidence"
    for index, expected in enumerate(scenario.turns):
        if index in result.interrupted_turns:
            continue
        actual = " ".join(event.get("text", "") for event in caller_events if event.get("caller_turn") == index)
        error_rate = word_error_rate(expected, actual)
        if error_rate > MAX_CALLER_WORD_ERROR_RATE:
            return False, f"caller history {index + 1}: WER={error_rate:.1%}; recognized={actual!r}"
    if not result.audio_bytes or not result.assistant_turns():
        return False, "no spoken reply"
    if len(result.turn_replies) != len(scenario.turns) or len(result.turn_audio_bytes) != len(scenario.turns):
        return False, "missing turn evidence"
    for index, (replies, size) in enumerate(zip(result.turn_replies, result.turn_audio_bytes, strict=True)):
        if index not in result.interrupted_turns and (
            not any(reply.strip() and normalize_spoken(reply).rstrip(" .!?") not in WAIT_LINES for reply in replies)
            or not size
        ):
            return False, f"caller turn {index + 1} lacks a spoken reply"
        if (
            index not in result.interrupted_turns
            and any(normalize_spoken(reply).rstrip(" .!?") in WAIT_LINES for reply in replies)
            and not turn_settled(
                [
                    {**event, "at": event.get("at", 0.0)}
                    for event in fold_transcript_events(result.events)
                    if event.get("caller_turn") == index
                ],
                math.inf,
            )
        ):
            return False, f"caller turn {index + 1} has wait audio without a delivered answer"
    if set(result.interrupted_turns) - (
        set(range(len(scenario.turns) - 1)) if scenario.key == "noise_bargein_shift" else set()
    ):
        return False, "unexpected interruption exemption"
    if (
        len(result.first_specialist_replies) != len(result.handoffs)
        or (not result.interrupted_turns and not all(result.first_specialist_replies))
        or (result.handoffs and not result.first_specialist_replies[-1])
    ):
        return False, "a specialist never replied"
    if scenario.key == "noise_bargein_shift" and not result.interrupted_turns:
        return False, "interruption was not exercised"
    return scenario.check(result)


def wilson_interval(passes: int, runs: int) -> tuple[float, float]:
    if not 0 <= passes <= runs or runs < 1:
        raise ValueError("Expected 0 <= passes <= runs and runs >= 1")
    z = 1.959963984540054
    rate = passes / runs
    denominator = 1 + z * z / runs
    center = (rate + z * z / (2 * runs)) / denominator
    radius = z * math.sqrt(rate * (1 - rate) / runs + z * z / (4 * runs * runs)) / denominator
    return max(0, center - radius), min(1, center + radius)


def select_scenarios(scenarios: list[Scenario], only: str, holdout: Path | None) -> list[Scenario]:
    known = {scenario.key for scenario in scenarios}
    if len(known) != len(scenarios):
        raise ValueError("Duplicate scenario keys")
    selected = {key.strip() for key in only.split(",") if key.strip()} if only else known
    if not selected or selected - known:
        raise ValueError(f"Unknown or empty selection: {sorted(selected - known)}")
    if holdout is not None:
        replacements = json.loads(holdout.read_text())
        if not isinstance(replacements, dict) or not replacements or set(replacements) - known:
            raise ValueError("Holdout must map known scenario keys to caller turns")
        for scenario in scenarios:
            if scenario.key not in replacements:
                continue
            turns = replacements[scenario.key]
            if (
                not isinstance(turns, list)
                or len(turns) != len(scenario.turns)
                or any(not isinstance(turn, str) or not turn.strip() or len(turn) > 2000 for turn in turns)
            ):
                raise ValueError(f"Invalid holdout turns for {scenario.key}")
            if [" ".join(turn.split()) for turn in turns] == [" ".join(turn.split()) for turn in scenario.turns]:
                raise ValueError(f"Holdout repeats the regression case: {scenario.key}")
        if only and selected - replacements.keys():
            raise ValueError("Holdout omits explicitly selected cases")
        selected &= replacements.keys()
        scenarios = [
            replace(scenario, turns=replacements[scenario.key]) for scenario in scenarios if scenario.key in selected
        ]
    result = [scenario for scenario in scenarios if scenario.key in selected]
    if not result:
        raise ValueError("No scenarios selected")
    return result


def report_runs(rows: list[dict], output: Path, scenarios: list[Scenario], repeats: int) -> bool:
    output.parent.mkdir(parents=True, exist_ok=True)
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["key"], []).append(row)
    summary = []
    for scenario in scenarios:
        key = scenario.key
        runs = groups.get(key, [])
        passes = sum(run["passed"] for run in runs)
        summary.append(
            {
                "key": key,
                "scenario_ids": scenario.scenario_ids,
                "passed": passes,
                "runs": len(runs),
                "pass_rate": passes / len(runs) if runs else None,
                "complete": len(runs) == repeats and {run["repeat"] for run in runs} == set(range(1, repeats + 1)),
                "wilson_95": wilson_interval(passes, len(runs)) if runs else None,
                "error_runs": sum(bool(run["result"]["errors"]) for run in runs),
            }
        )
    with TemporaryDirectory(prefix=f".{output.name}.", dir=output.parent) as staging:
        checkpoint = Path(staging) / output.name
        checkpoint.write_text(
            json.dumps(
                {
                    "transport": "web-call",
                    "requested_repeats": repeats,
                    "planned_cases": [
                        {"key": case.key, "scenario_ids": case.scenario_ids, "turns": case.turns, "expect": case.expect}
                        for case in scenarios
                    ],
                    "summary": summary,
                    "runs": rows,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        checkpoint.replace(output)
    return (
        bool(summary)
        and set(groups) == {case.key for case in scenarios}
        and all(row["passed"] for row in rows)
        and all(group["complete"] for group in summary)
    )


async def run_batch(
    scenarios: list[Scenario],
    entry_id: str,
    args: argparse.Namespace,
    rows: list[dict],
    fixture: dict,
    planned: list[Scenario],
    source_files: set[Path],
) -> None:
    sources = {
        Path(__file__),
        Path(caller_clip.__code__.co_filename),
        Path(get_or_create_assistant_by_name.__code__.co_filename),
        Path(__file__).with_name("_caller_bridge.py"),
        Path(__file__).with_name("_caller_stream.py"),
        Path(__file__).with_name("_web_call.py"),
        Path(__file__).with_name("_spoken.py"),
    }
    sources.update(source_files)
    if bank := getattr(args, "caller_bank", None):
        sources.add(bank)
    sources.update(Path(scenario.check.__code__.co_filename) for scenario in scenarios)
    source_hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(sources)}
    for scenario in scenarios:
        passes = 0
        for repeat in range(args.runs):
            started_at = datetime.now(UTC).isoformat()
            try:
                token = bearer_token(get_auth_headers(API_BASE_URL, args.email, args.password))
                result = await run_scenario(
                    token,
                    entry_id,
                    scenario,
                    barge_in=scenario.key == "noise_bargein_shift",
                    recording_directory=args.output.parent
                    / f"{args.output.stem}-audio"
                    / f"{scenario.key}-{repeat + 1}"
                    if scenario.recordings
                    else None,
                )
            except Exception as exc:
                result = RunResult(errors=[f"attempt failed: {type(exc).__name__}: {exc}"])
            passed, detail = score(scenario, result)
            passes += passed
            case = {
                "key": scenario.key,
                "scenario_ids": scenario.scenario_ids,
                "turns": scenario.turns,
                "expect": scenario.expect,
                "opening": scenario.opening,
            }
            if scenario.recordings:
                case["caller_recordings"] = [
                    {
                        "path": str(turn.path),
                        "pcm_sha256": turn.pcm_sha256,
                        "continuation_window": turn.continuation_window,
                    }
                    for turn in scenario.recordings
                ]
            rows.append(
                {
                    **case,
                    "repeat": repeat + 1,
                    "requested_runs": args.runs,
                    "started_at": started_at,
                    "case_set": "holdout" if args.holdout else "regression",
                    "entry_id": entry_id,
                    "case_sha256": hashlib.sha256(
                        json.dumps(case, ensure_ascii=False, sort_keys=True).encode()
                    ).hexdigest(),
                    "requested_fixture": fixture,
                    "fixture_sha256": hashlib.sha256(
                        json.dumps(fixture, ensure_ascii=False, sort_keys=True).encode()
                    ).hexdigest(),
                    "source_sha256": source_hashes,
                    "declared_voice_answer_model": VOICE_ANSWER_MODEL,
                    "passed": passed,
                    "detail": detail,
                    "result": asdict(result),
                }
            )
            report_runs(rows, args.output, planned, args.runs)
            print(
                f"  {scenario.key} [{', '.join(scenario.scenario_ids)}] {repeat + 1}/{args.runs}: "
                f"{'PASS' if passed else 'FAIL'} — {detail}",
                flush=True,
            )
            await asyncio.sleep(args.gap)
        low, high = wilson_interval(passes, args.runs)
        print(f"  {passes}/{args.runs}; Wilson 95% {low:.1%}–{high:.1%}")


def positive_runs(value: str) -> int:
    runs = int(value)
    if runs < 1:
        raise argparse.ArgumentTypeError("At least one run is required")
    return runs


def nonnegative_gap(value: str) -> float:
    gap = float(value)
    if not math.isfinite(gap) or gap < 0:
        raise argparse.ArgumentTypeError("Gap must be finite and nonnegative")
    return gap


def conversation_parser(description: str, output_prefix: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--email", default=DEFAULT_EMAIL)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--runs", type=positive_runs, default=3)
    parser.add_argument("--gap", type=nonnegative_gap, default=7.0)
    parser.add_argument("--only", default="", help="comma-separated scenario keys to run (default: the whole set)")
    parser.add_argument(
        "--holdout",
        type=Path,
        help="JSON mapping case keys to fresh equivalent caller turns; scored separately",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output") / f"{output_prefix}-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.json",
    )
    return parser
