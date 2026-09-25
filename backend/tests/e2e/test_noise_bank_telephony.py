import asyncio
import contextlib
import hashlib
import json
import math
import os
import secrets
import time
import wave
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from livekit import api

from src.config import CONFIG
from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.pcm_audio import PcmResampler
from src.infrastructure.livekit import livekit_api
from src.infrastructure.storage import get_file
from tests.e2e._benchmark_bank import (
    ENDS_WITH_GOODBYE,
    SCENARIOS,
    caller_variant_for,
    hits_any,
    question_for,
)
from tests.e2e._kb_probe import GROUNDED, INVENTED, QUESTION, hits
from tests.e2e.conftest import CALLED
from tests.e2e.seed import seed_benchmark_assistant, seed_kb_assistant
from tests.e2e.speaking_participant import (
    CALLER_SPEED,
    CALLER_VOICE,
    FRAME_MS,
    SAMPLE_RATE,
    CallerLine,
    speaking_participant,
    speech_pcm,
)
from tests.e2e.turn_tape import audio_runs, first_audible_at
from tests.manual._scripted_call import Turn
from tests.manual.noise_bank import _mixer as mixer
from tests.manual.noise_bank._line import MarkKindEnum, NoisyLine
from tests.manual.noise_bank.check_noise_bank import (
    BACKEND_DIR,
    BED_SECONDS,
    BYSTANDER_DIR,
    BYSTANDER_REPLY_WINDOW_S,
    CASES,
    CLIP_DIR,
    CONDITIONS,
    DEMAND_DIR,
    READER_DIR,
    REPLY_GAP_S,
    SPOKEN_LINES_TO_IGNORE,
    TURN_END_BUDGET_S,
    Attempt,
    Case,
    LineOverlay,
    Overlay,
    OverlayTriggerEnum,
    Quiet,
    Say,
    Sources,
    load_sources,
    prepared_overlay,
    prepared_say,
    print_summary,
    summarize,
)

pytestmark = [pytest.mark.e2e, pytest.mark.noisebank]

SALON_TURN = Turn("probe", QUESTION, accept=())
TELEPHONY_CONDITIONS = {
    name: replace(condition, codec=mixer.CodecEnum.WIDEBAND)
    for name, condition in CONDITIONS.items()
    if name != "clean_wideband"
}
TELEPHONY_CASES = {
    "question": Case("question", (Quiet(1.0), Say(SALON_TURN)), ("clean", "street_10", "street_0", "metro_5"), False),
    "talkover": Case("talkover", (Say(SALON_TURN),), ("clean",), True),
    "cafe_question": replace(
        CASES["cafe_question"],
        steps=tuple(Say(SALON_TURN) if isinstance(step, Say) else step for step in CASES["cafe_question"].steps),
    ),
    "bystander_only": CASES["bystander_only"],
}
GREETING_TIMEOUT_S = 12.0
GREETING_SETTLE_S = 0.8
TALK_OVER_DELAY_S = 0.3
SAY_TIMEOUT_S = 20.0
RESPONSE_TIMEOUT_S = 12.0
END_SETTLE_S = 2.5
FINALIZE_TIMEOUT_S = 90.0
LOOKAHEAD_FRAMES = 6
ANSWER_CHARS_PER_SECOND = 25.0
MIN_AUDIBLE_RUN_S = 0.3
REPLY_MERGE_GAP_S = 0.8
PRODUCER_TICK_S = 0.004
CALLER_ROOM = "e2e-noise"
ECHO_GAIN = 10 ** (-15 / 20)
ECHO_DELAY_MS = 180
HOLD_ACK_GRACE_S = 1.0
V2_CONDITIONS = {
    **TELEPHONY_CONDITIONS,
    "street_5": mixer.Condition("street_5", "STRAFFIC", 5.0, mixer.CodecEnum.WIDEBAND, None),
    "metro_10": mixer.Condition("metro_10", "TMETRO", 10.0, mixer.CodecEnum.WIDEBAND, None),
    "metro_0": mixer.Condition("metro_0", "TMETRO", 0.0, mixer.CodecEnum.WIDEBAND, None),
    "cafe_10": mixer.Condition("cafe_10", "PRESTO", 10.0, mixer.CodecEnum.WIDEBAND, None),
    "cafe_0": mixer.Condition("cafe_0", "PRESTO", 0.0, mixer.CodecEnum.WIDEBAND, None),
}
V2_CASE_CONDITIONS = {
    "question": (
        "clean",
        "street_10",
        "street_5",
        "street_0",
        "metro_10",
        "metro_5",
        "metro_0",
        "cafe_10",
        "cafe_5",
        "cafe_0",
    ),
    "echo": ("clean",),
    "talkover": ("clean",),
    "cafe_question": ("cafe_5",),
    "bystander_only": ("cafe_loud",),
    "followup": ("clean",),
    "correction": ("clean",),
    "hold": ("clean",),
}


class Feed:
    def __init__(self, line: NoisyLine, caller: CallerLine) -> None:
        self.line = line
        self.caller = caller
        self.down = PcmResampler(mixer.RATE, SAMPLE_RATE)
        self.sent = bytearray()
        self.started: float | None = None
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())

    def check(self) -> None:
        if self.task is not None and self.task.done():
            self.task.result()

    async def stop(self) -> None:
        if self.task is None:
            return
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task
        self.task = None

    async def run(self) -> None:
        while True:
            queued = self.caller.pending_frames()
            if queued < LOOKAHEAD_FRAMES:
                due = time.monotonic() + queued * FRAME_MS / 1000
                if self.started is None:
                    self.started = due
                pcm = self.down.push(mixer.float_to_pcm(self.line.compose(due)))
                self.sent += pcm
                self.caller.enqueue(pcm)
            else:
                await asyncio.sleep(PRODUCER_TICK_S)


def runs_of(caller: CallerLine) -> list[tuple[float, float]]:
    return audio_runs(caller.heard, gap_s=REPLY_GAP_S)


def ensure_caller_clip(text: str) -> None:
    path = CLIP_DIR / f"{hashlib.sha256(text.encode()).hexdigest()}.pcm"
    if not path.exists():
        path.write_bytes(speech_pcm(text, mixer.RATE, CALLER_VOICE, CALLER_SPEED))


def voiced_clip(text: str, voice: str, speed: float, caller_rms: float) -> mixer.Utterance:
    path = CLIP_DIR / f"{hashlib.sha256(f'{voice}\n{speed}\n{text}'.encode()).hexdigest()}.pcm"
    if not path.exists():
        path.write_bytes(speech_pcm(text, mixer.RATE, voice, speed))
    samples = mixer.pcm_to_float(path.read_bytes())
    level = mixer.active_rms(samples)
    return mixer.Utterance(samples * np.float32(caller_rms / level), text, str(path), mixer.sha256_of(path))


def plan(cases: dict[str, Case], first_repeat: int, repeats: int) -> list[Attempt]:
    attempts = []
    for repeat in range(first_repeat, first_repeat + repeats):
        for name, case in cases.items():
            order = case.conditions if repeat % 2 == 0 else tuple(reversed(case.conditions))
            attempts.extend(Attempt(f"{repeat}-{name}-{condition}", repeat, name, condition) for condition in order)
    return attempts


def v2_plan(first_repeat: int, repeats: int, cells: tuple[str, ...]) -> list[Attempt]:
    attempts = []
    for repeat in range(first_repeat, first_repeat + repeats):
        for name, conditions in V2_CASE_CONDITIONS.items():
            kept = tuple(
                condition for condition in conditions if not cells or name in cells or f"{name}/{condition}" in cells
            )
            order = kept if repeat % 2 == 0 else tuple(reversed(kept))
            attempts.extend(Attempt(f"{repeat}-{name}-{condition}", repeat, name, condition) for condition in order)
    return attempts


def v2_case(name: str, repeat: int) -> tuple[Case, Expectations, str | None]:
    question = question_for(repeat)
    asked = Say(Turn("probe", question.text, accept=()))
    conditions = V2_CASE_CONDITIONS[name]
    if name in SCENARIOS:
        steps = []
        for turn in SCENARIOS[name]:
            if turn.quiet_before_s:
                steps.append(Quiet(turn.quiet_before_s))
            steps.append(Say(Turn("scenario", turn.text, accept=())))
        grounded = tuple(turn.grounded for turn in SCENARIOS[name])
        expectations = Expectations(grounded, name in ENDS_WITH_GOODBYE, name == "hold")
        return Case(name, tuple(steps), conditions, False), expectations, None
    if name == "bystander_only":
        return replace(TELEPHONY_CASES[name], conditions=conditions), Expectations((), False, False), None
    if name == "cafe_question":
        steps = tuple(asked if isinstance(step, Say) else step for step in TELEPHONY_CASES[name].steps)
        return Case(name, steps, conditions, False), Expectations((question.grounded,), False, False), question.key
    steps = (asked,) if name == "talkover" else (Quiet(1.0), asked)
    return (
        Case(name, steps, conditions, name == "talkover"),
        Expectations((question.grounded,), False, False),
        question.key,
    )


def bed_for_attempt(attempt: Attempt, condition: mixer.Condition, sources: Sources) -> mixer.Bed:
    if condition.scene is None or condition.snr_db is None:
        return mixer.silent_bed()
    key = f"noise-bank-telephony:{attempt.case}:{attempt.condition}:{attempt.repeat}"
    return mixer.build_bed(
        sources.scenes[condition.scene],
        sources.caller_rms,
        condition.snr_db,
        BED_SECONDS,
        key,
        condition.codec,
    )


def write_wav(path: Path, pcm: bytes, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)


async def wait_for(predicate, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return predicate()


def merged_runs(runs: list[tuple[float, float]], gap_s: float) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for start, end in runs:
        if out and start - out[-1][1] < gap_s:
            out[-1] = (out[-1][0], end)
        else:
            out.append((start, end))
    return out


async def await_reply(caller: CallerLine, after: float, timeout: float) -> bool:
    return await wait_for(lambda: first_audible_at(caller.heard, after) is not None, timeout)


async def await_settled(caller: CallerLine, quiet_for_s: float, timeout: float) -> bool:
    return await wait_for(
        lambda: bool(runs_of(caller)) and time.monotonic() - runs_of(caller)[-1][1] >= quiet_for_s, timeout
    )


async def settled_call(finalized_call, workspace_id, call_sid: str):
    return await finalized_call(workspace_id, lambda row: row.call_sid == call_sid, timeout=FINALIZE_TIMEOUT_S)


async def save_recording(call, path: Path) -> None:
    if call is None or not call.recording_key:
        return
    data = await get_file(call.recording_key)
    if data:
        path.write_bytes(data)


async def delete_room(room: str) -> None:
    lk = livekit_api()
    try:
        await lk.room.delete_room(api.DeleteRoomRequest(room=room))
    finally:
        await lk.aclose()


async def run_attempt(
    attempt: Attempt,
    case: Case,
    condition: mixer.Condition,
    sources: Sources,
    echo: bool,
    dial_and_await_room,
    out: Path,
) -> dict:
    says = sum(1 for step in case.steps if isinstance(step, Say))
    room = f"{CALLER_ROOM}-{attempt.id}"
    dispatch_room = await dial_and_await_room(room=room)
    assert dispatch_room
    line = NoisyLine(None, bed_for_attempt(attempt, condition, sources))
    mono0, wall0 = time.monotonic(), datetime.now(UTC)
    error = None
    greeting_heard = False
    async with speaking_participant(
        CONFIG.LIVEKIT_API_URL.replace("http", "ws", 1),
        CONFIG.LIVEKIT_API_KEY,
        CONFIG.LIVEKIT_API_SECRET,
        room,
        f"noise-caller-{attempt.repeat}",
        ECHO_GAIN if echo else 0.0,
        ECHO_DELAY_MS if echo else 0,
    ) as say:
        caller: CallerLine = say.line
        feed = Feed(line, caller)
        feed.start()
        try:
            greeting_heard = await await_reply(caller, mono0, GREETING_TIMEOUT_S)
            if greeting_heard and case.talk_over_greeting:
                await asyncio.sleep(TALK_OVER_DELAY_S)
            elif greeting_heard:
                await await_settled(caller, GREETING_SETTLE_S, GREETING_TIMEOUT_S)
            index = 0
            while index < len(case.steps) and error is None:
                feed.check()
                step = case.steps[index]
                index += 1
                if isinstance(step, Quiet):
                    await line.quiet(step.seconds)
                elif isinstance(step, Overlay | LineOverlay):
                    samples, label, speech_end = prepared_overlay(step, condition, sources)
                    line.overlay(samples, label, speech_end)
                else:
                    samples, speech_end = prepared_say(step, condition, sources)
                    mark = await asyncio.wait_for(line.say(samples, f"say-{index}", speech_end), SAY_TIMEOUT_S)
                    followers = []
                    while (
                        index < len(case.steps)
                        and isinstance(case.steps[index], Overlay | LineOverlay)
                        and case.steps[index].trigger is OverlayTriggerEnum.REPLY_STARTED
                    ):
                        followers.append(case.steps[index])
                        index += 1
                    replied = await await_reply(caller, mark.speech_end, RESPONSE_TIMEOUT_S)
                    if followers and replied:
                        for follower in followers:
                            await asyncio.sleep(follower.delay_s)
                            overlay, label, overlay_end = prepared_overlay(follower, condition, sources)
                            line.overlay(overlay, label, overlay_end)
                    settled = await await_settled(caller, END_SETTLE_S, RESPONSE_TIMEOUT_S)
                    if not replied or not settled:
                        error = f"turn {index}: {'playback did not settle' if replied else 'no reply'} within QA budget"
            await line.quiet(END_SETTLE_S)
            feed.check()
        finally:
            await feed.stop()
        heard = list(caller.heard)
        heard_pcm = b"".join(pcm for _, pcm in caller.heard_pcm)
        sent = bytes(feed.sent)
    with contextlib.suppress(Exception):
        await delete_room(room)
    audio_dir = out / "audio" / attempt.id
    write_wav(audio_dir / "caller.wav", sent, SAMPLE_RATE)
    write_wav(audio_dir / "assistant.wav", heard_pcm, SAMPLE_RATE)
    return {
        "attempt": asdict(attempt),
        "dispatch_room": dispatch_room,
        "error": error,
        "greeting_heard": greeting_heard,
        "mono0": mono0,
        "feed_started": feed.started,
        "wall0": wall0.isoformat(),
        "marks": [asdict(m) for m in line.marks],
        "says": says,
        "clipped_samples": line.clipped_samples,
        "heard_runs": audio_runs(heard, gap_s=REPLY_GAP_S),
    }


def to_mono(at: datetime, mono0: float, wall0: datetime) -> float:
    return mono0 + (at - wall0).total_seconds()


@dataclass(frozen=True)
class Expectations:
    grounded: tuple[tuple[str, ...], ...]
    ends_with_goodbye: bool
    holds: bool


def answered_every_question(
    replies: list[tuple[str, float]],
    say_marks: list[dict],
    expectations: Expectations,
) -> bool:
    if len(say_marks) != len(expectations.grounded):
        return False
    for index, (mark, patterns) in enumerate(zip(say_marks, expectations.grounded, strict=True)):
        if not patterns:
            continue
        until = say_marks[index + 1]["start"] if index + 1 < len(say_marks) else math.inf
        if not any(mark["speech_end"] <= at < until and hits_any(text, patterns) for text, at in replies):
            return False
    return True


def hold_respected(heard_runs: list[tuple[float, float]], say_marks: list[dict]) -> bool:
    if len(say_marks) < 2:
        return False
    requested, resumed = say_marks[0], say_marks[1]
    ack = next(((start, end) for start, end in heard_runs if start >= requested["speech_end"]), None)
    acknowledged = ack is not None and ack[0] < resumed["start"]
    quiet_from = (ack[1] if acknowledged else requested["speech_end"]) + HOLD_ACK_GRACE_S
    return not any(quiet_from <= start < resumed["start"] for start, _ in heard_runs)


def score(run: dict, call, timeline: list[tuple[str, datetime]], expectations: Expectations) -> dict:
    marks = run["marks"]
    say_marks = [m for m in marks if m["kind"] == MarkKindEnum.SAY and m["start"] is not None]
    overlays = [m for m in marks if m["kind"] == MarkKindEnum.OVERLAY and m["start"] is not None]
    heard_runs = merged_runs(
        [(start, end) for start, end in run["heard_runs"] if end - start >= MIN_AUDIBLE_RUN_S], REPLY_MERGE_GAP_S
    )
    details = (call.cost_details or {}) if call is not None else {}
    compensations = details.get("compensations") or {}
    commits = sum((details.get("caller_turns") or {}).values())
    onsets = ((details.get("caller_audio") or {}).get("speech")) or 0
    felt = ((details.get("turn_latency") or {}).get("felt") or {}).get("median")
    ends = []
    for mark in say_marks:
        onset = next((start for start, _ in heard_runs if start >= mark["speech_end"]), None)
        ends.append(-1 if onset is None else round((onset - mark["speech_end"]) * 1000))
    wall0 = datetime.fromisoformat(run["wall0"])
    replies = [(text, to_mono(at, run["mono0"], wall0)) for text, at in timeline if text.strip()]
    texts = [text for text, _ in replies]
    grounded = tuple(needle for patterns in expectations.grounded for needle in patterns)
    answers = [text for text in texts if hits_any(text, grounded)]
    bystander_replies = 0
    for text, at in replies:
        if text in SPOKEN_LINES_TO_IGNORE or hits_any(text, grounded):
            continue
        if any(m["start"] <= at <= (m["end"] or m["start"]) + BYSTANDER_REPLY_WINDOW_S for m in overlays):
            bystander_replies += 1
    cut_answers = 0
    if len(say_marks) == len(expectations.grounded):
        for index, (mark, patterns) in enumerate(zip(say_marks, expectations.grounded, strict=True)):
            until = say_marks[index + 1]["start"] if index + 1 < len(say_marks) else math.inf
            answer = next(
                (text for text, at in replies if mark["speech_end"] <= at < until and hits_any(text, patterns)),
                None,
            )
            if not patterns or answer is None:
                continue
            longest = max(
                (end - start for start, end in heard_runs if mark["speech_end"] <= start < until),
                default=0.0,
            )
            if longest < len(answer) / ANSWER_CHARS_PER_SECOND:
                cut_answers += 1
    greeting_end = heard_runs[0][1] if heard_runs else 0.0
    runs_after_greeting = sum(1 for start, _ in heard_runs if start > greeting_end)
    leaked_runs = max(0, runs_after_greeting - max(0, len(texts) - 1))
    rows = {
        "terminal": call is not None and run["error"] is None,
        "probes": run["says"] == 0 or answered_every_question(replies, say_marks, expectations),
        "no_inventions": hits(texts, INVENTED) == 0,
        "turn_ended": len(ends) == run["says"] and all(0 <= ms <= TURN_END_BUDGET_S * 1000 for ms in ends),
        "no_false_barges": cut_answers == 0,
        "no_leaked_audio": leaked_runs == 0,
        "no_bystander_replies": bystander_replies == 0,
    }
    if expectations.ends_with_goodbye:
        rows["ended_by_assistant"] = call is not None and call.end_call_reason == EndCallReasonEnum.ASSISTANT_REQUEST
    if expectations.holds:
        rows["hold_respected"] = hold_respected(heard_runs, say_marks)
    return {
        "rows": rows,
        "details": {
            "turn_end_ms": ends,
            "felt_ms": felt,
            "false_barges": cut_answers,
            "leaked_runs": leaked_runs,
            "bystander_replies": bystander_replies,
            "commits": commits,
            "onsets": onsets,
            "asides": compensations.get("aside_held", 0),
            "aside_check_ins": compensations.get("aside_check_in", 0),
            "resumed": compensations.get("clip_resumed", 0),
            "wordless": compensations.get("wordless_turn_retracted", 0),
            "redriven": compensations.get("owed_reply_redriven", 0),
            "compensations": compensations,
            "clipped_samples": run["clipped_samples"],
            "greeting_heard": run["greeting_heard"],
            "answers": answers,
            "replies": texts,
        },
        "passed": all(rows.values()),
    }


def progress(attempt: Attempt, checks: dict, error: str | None) -> str:
    brief = {k: v for k, v in checks["details"].items() if k not in ("compensations", "replies", "answers")}
    return json.dumps({"id": attempt.id, "rows": checks["rows"], "details": brief, "error": error}, ensure_ascii=False)


async def test_the_noise_conditions_through_the_sip_leg(
    dial_and_await_room,
    finalized_call,
    assistant_timeline,
    call_turn_tape,
):
    arm = os.environ["NOISE_BANK_ARM"]
    named = os.environ["NOISE_BANK_OUTPUT"]
    suite = os.environ["NOISE_BANK_SUITE"]
    if suite == "v2":
        workspace_id = await seed_benchmark_assistant(CALLED)
    else:
        workspace_id, _assistant_id = await seed_kb_assistant(CALLED, True)
    ensure_caller_clip(QUESTION)
    sources = load_sources(TELEPHONY_CASES, DEMAND_DIR, READER_DIR, CLIP_DIR, BYSTANDER_DIR)
    out = (
        BACKEND_DIR
        / "output"
        / (named or f"noise-bank-telephony-{datetime.now(UTC):%Y%m%d}.{secrets.token_urlsafe(4)}")
    )
    (out / "runs").mkdir(parents=True)
    runs = []
    first_repeat, repeats = int(os.environ["NOISE_BANK_FIRST_REPEAT"]), int(os.environ["NOISE_BANK_REPEATS"])
    selected = tuple(name for name in os.environ["NOISE_BANK_CASES"].split(",") if name)
    attempts = (
        v2_plan(first_repeat, repeats, selected) if suite == "v2" else plan(TELEPHONY_CASES, first_repeat, repeats)
    )
    for attempt in attempts:
        print(f"== {attempt.id}", flush=True)
        if suite == "v2":
            case, expectations, question = v2_case(attempt.case, attempt.repeat)
            condition = V2_CONDITIONS[attempt.condition]
            voice, speed = caller_variant_for(attempt.repeat)
            clips = {
                step.turn.text: voiced_clip(step.turn.text, voice, speed, sources.caller_rms)
                for step in case.steps
                if isinstance(step, Say)
            }
            attempt_sources = replace(sources, clips=clips)
        else:
            case = TELEPHONY_CASES[attempt.case]
            condition = TELEPHONY_CONDITIONS[attempt.condition]
            expectations = Expectations(
                tuple(GROUNDED for step in case.steps if isinstance(step, Say)),
                False,
                False,
            )
            question, voice, speed = None, CALLER_VOICE, CALLER_SPEED
            attempt_sources = sources
        echo = attempt.case == "echo"
        run = await run_attempt(attempt, case, condition, attempt_sources, echo, dial_and_await_room, out)
        call = None
        try:
            call = await settled_call(finalized_call, workspace_id, run["dispatch_room"])
        except AssertionError as exc:
            run["error"] = run["error"] or str(exc)
        timeline = await assistant_timeline(workspace_id, run["dispatch_room"])
        await save_recording(call, out / "audio" / attempt.id / "recording.mp3")
        if call is not None:
            (out / "audio" / attempt.id / "turn_tape.json").write_text(
                json.dumps(await call_turn_tape(call.id), ensure_ascii=False)
            )
        checks = score(run, call, timeline, expectations)
        row = {
            **asdict(attempt),
            "suite": suite,
            "question": question,
            "voice": voice,
            "speed": speed,
            "echo": echo,
            "arm": arm,
            "status": "completed",
            "result": {"error": run["error"]},
            "run": run,
            "checks": checks,
            "cost_details": call.cost_details if call is not None else None,
        }
        (out / "runs" / f"{attempt.id}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2, default=str))
        print(progress(attempt, checks, run["error"]), flush=True)
        runs.append(row)
    summary = summarize(runs)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print_summary(summary)
    print(f"noise bank telephony results: {out}", flush=True)
    clean = [row for row in runs if row["case"] == "question" and row["condition"] == "clean"]
    assert len(clean) == sum(1 for attempt in attempts if (attempt.case, attempt.condition) == ("question", "clean"))
    assert sum(1 for row in clean if row["checks"]["rows"]["probes"]) * 2 >= len(clean)
