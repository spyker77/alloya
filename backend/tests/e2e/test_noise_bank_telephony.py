import asyncio
import contextlib
import hashlib
import json
import math
import os
import secrets
import time
import wave
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import numpy as np
import pytest
from livekit import api
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.ai.models import (
    MODEL_REGISTRY,
    STREAMING_STT_MODEL,
    Unit,
    price_usage,
    stt_billed_seconds,
)
from src.config import CONFIG
from src.enums.telephony import EndCallReasonEnum
from src.handlers.call_helpers.pcm_audio import PcmResampler
from src.infrastructure.db import engine
from src.infrastructure.livekit import livekit_api
from src.infrastructure.speechkit import SpeechWord
from src.infrastructure.storage import get_file
from src.infrastructure.transcription import CLIP_TRANSCRIPTION_TIMEOUT_SECONDS, ClipTranscriptionUsage, transcribe_clip
from src.models.call import Call
from src.models.cost_event import CostEvent
from tests.e2e._benchmark_bank import (
    BENCHMARK_KB,
    END_SETTLE_S,
    ENDS_WITH_GOODBYE,
    FINALIZE_TIMEOUT_S,
    GREETING_SETTLE_S,
    GREETING_TIMEOUT_S,
    RESPONSE_TIMEOUT_S,
    SCENARIOS,
    TURN_END_BUDGET_S,
    V1_ATTEMPT_TIMEOUT_S,
    V1_CASE_CONDITIONS,
    caller_variant_for,
    question_for,
    source_hash,
    v1_cells,
)
from tests.e2e._kb_probe import GROUNDED, INVENTED, QUESTION, hits
from tests.e2e.seed import KB_ASSISTANT_KB
from tests.e2e.speaking_participant import (
    CALLER_SPEED,
    CALLER_VOICE,
    FRAME_MS,
    SAMPLE_RATE,
    CallerLine,
    speaking_participant,
)
from tests.e2e.turn_tape import audio_runs, first_audible_at
from tests.manual._judge import JUDGE_TIMEOUT_SECONDS
from tests.manual._scripted_call import Turn
from tests.manual.noise_bank import _mixer as mixer
from tests.manual.noise_bank._answer import assess_answer
from tests.manual.noise_bank._line import MarkKindEnum, NoisyLine
from tests.manual.noise_bank.benchmark_report import ALL, cell, preflight_v1, source_identity, tabulate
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
    Attempt,
    Case,
    LineOverlay,
    Overlay,
    OverlayTriggerEnum,
    Quiet,
    Say,
    Sources,
    data_manifest,
    prepared_overlay,
    prepared_say,
)

pytestmark = pytest.mark.noisebank

SALON_TURN = Turn("probe", QUESTION, accept=())
TELEPHONY_CONDITIONS = {
    name: replace(condition, codec=mixer.CodecEnum.WIDEBAND)
    for name, condition in CONDITIONS.items()
    if name != "clean_wideband"
}
TELEPHONY_CASES = {
    "question": Case("question", (Quiet(1.0), Say(SALON_TURN)), V1_CASE_CONDITIONS["question"], False),
    "talkover": Case("talkover", (Say(SALON_TURN),), V1_CASE_CONDITIONS["talkover"], True),
    "cafe_question": replace(
        CASES["cafe_question"],
        steps=tuple(Say(SALON_TURN) if isinstance(step, Say) else step for step in CASES["cafe_question"].steps),
        conditions=V1_CASE_CONDITIONS["cafe_question"],
    ),
    "bystander_only": replace(CASES["bystander_only"], conditions=V1_CASE_CONDITIONS["bystander_only"]),
}
TALK_OVER_DELAY_S = 0.3
SAY_TIMEOUT_S = 20.0
V2_ATTEMPT_TIMEOUT_S = 180.0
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


class AttemptStatusEnum(StrEnum):
    UNSTARTED = "unstarted"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RecognitionStatusEnum(StrEnum):
    UNAVAILABLE = "unavailable"
    RECOGNIZED = "recognized"
    FAILED = "failed"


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


def cached_sources(cases: dict[str, Case]) -> Sources:
    preflight_v1(BACKEND_DIR)
    clips = {}
    lines = {}
    readers = {}
    scenes = {}
    for case in cases.values():
        for name in case.conditions:
            scene = TELEPHONY_CONDITIONS[name].scene
            if scene is not None and scene not in scenes:
                scenes[scene] = mixer.load_scene(DEMAND_DIR, scene)
        for step in case.steps:
            if isinstance(step, Say):
                clips[step.turn.text] = mixer.load_caller_clip(CLIP_DIR, step.turn.text)
            elif isinstance(step, LineOverlay):
                path = BYSTANDER_DIR / f"{hashlib.sha256(f'{step.voice}\n{step.text}'.encode()).hexdigest()}.pcm"
                lines[step.text] = mixer.Utterance(
                    mixer.pcm_to_float(path.read_bytes()), step.text, str(path), mixer.sha256_of(path)
                )
            elif isinstance(step, Overlay):
                readers[step.reader, step.index] = mixer.load_reader(READER_DIR, step.reader, step.index)
    sources = Sources(scenes, readers, lines, clips, mixer.active_rms(clips[QUESTION].samples))
    if sources.caller_rms <= mixer.SILENCE_FLOOR:
        raise ValueError("cached caller source contains no active speech")
    return sources


def voiced_clip(text: str, voice: str, speed: float, caller_rms: float) -> mixer.Utterance:
    path = CLIP_DIR / f"{hashlib.sha256(f'{voice}\n{speed}\n{text}'.encode()).hexdigest()}.pcm"
    samples = mixer.pcm_to_float(path.read_bytes())
    level = mixer.active_rms(samples)
    if level <= mixer.SILENCE_FLOOR:
        raise ValueError(f"cached caller source contains no active speech: {path}")
    return mixer.Utterance(samples * np.float32(caller_rms / level), text, str(path), mixer.sha256_of(path))


def plan(cases: dict[str, Case], first_repeat: int, repeats: int) -> list[Attempt]:
    assert {name: case.conditions for name, case in cases.items()} == V1_CASE_CONDITIONS
    return [
        Attempt(f"{repeat}-{name}-{condition}", repeat, name, condition)
        for repeat, name, condition in v1_cells(first_repeat, repeats)
    ]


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


async def observe_answer(caller: CallerLine, speech_end: float) -> bool:
    await asyncio.sleep(max(0.0, speech_end + RESPONSE_TIMEOUT_S - time.monotonic()))
    return await wait_for(
        lambda: (
            first_audible_at(caller.heard, speech_end) is not None
            and time.monotonic() - runs_of(caller)[-1][1] >= END_SETTLE_S
        ),
        RESPONSE_TIMEOUT_S,
    )


async def settled_call(finalized_call, workspace_id, call_sid: str):
    return await finalized_call(workspace_id, lambda row: row.call_sid == call_sid, timeout=FINALIZE_TIMEOUT_S)


async def save_recording(call, path: Path) -> None:
    if call is None or not call.recording_key:
        return
    data = await get_file(call.recording_key)
    if data:
        path.write_bytes(data)


async def cost_snapshot(workspace_id, call_sid: str | None) -> dict:
    if call_sid is None:
        return {"call_id": None, "cost_events": None, "cost_captured_at": datetime.now(UTC).isoformat()}
    async with AsyncSession(engine, expire_on_commit=False) as db:
        call = await db.scalar(select(Call).where(Call.workspace_id == workspace_id, Call.call_sid == call_sid))
        if call is None:
            return {"call_id": None, "cost_events": None, "cost_captured_at": datetime.now(UTC).isoformat()}
        events = list(await db.scalars(select(CostEvent).where(CostEvent.call_id == call.id).order_by(CostEvent.id)))
        return {
            "call_id": str(call.id),
            "call_status": call.status.value,
            "assistant_config": call.assistant_config,
            "cost_captured_at": datetime.now(UTC).isoformat(),
            "cost_events": [
                {
                    "id": str(event.id),
                    "category": event.category,
                    "source": event.source,
                    "amount_minor": event.amount_minor,
                    "currency": event.currency.value,
                    "detail": event.detail,
                }
                for event in events
            ],
        }


async def recognize_received(path: Path) -> dict:
    with wave.open(str(path), "rb") as audio:
        if audio.getnchannels() != 1 or audio.getsampwidth() != 2 or audio.getframerate() != SAMPLE_RATE:
            raise ValueError(f"invalid receiver PCM16 artifact: {path}")
        pcm = audio.readframes(audio.getnframes())
    usage = ClipTranscriptionUsage()
    evaluation = {
        "status": RecognitionStatusEnum.UNAVAILABLE,
        "audio": str(path),
        "audio_sha256": hashlib.sha256(pcm).hexdigest(),
        "duration_s": len(pcm) / (SAMPLE_RATE * 2),
        "model": STREAMING_STT_MODEL,
        "text": "",
        "words": [],
        "error": None,
        "cost_known": False,
        "provider_amount": None,
        "currency": MODEL_REGISTRY[STREAMING_STT_MODEL].currency.value,
        "estimated": True,
    }
    try:
        chunks = []
        async for words in transcribe_clip(pcm, SAMPLE_RATE, usage):
            chunks.append(" ".join(word.text for word in words))
            evaluation["words"].extend(asdict(word) for word in words)
            evaluation["text"] = " ".join(chunks)
        if usage.completed and evaluation["text"].strip():
            evaluation["status"] = RecognitionStatusEnum.RECOGNIZED
    except Exception as exc:
        evaluation.update({"status": RecognitionStatusEnum.FAILED, "error": f"{type(exc).__name__}: {exc}"})
    evaluation["usage"] = asdict(usage)
    if usage.completed and usage.sent_bytes:
        evaluation["cost_known"] = True
        evaluation["provider_amount"] = price_usage(
            STREAMING_STT_MODEL,
            {Unit.INPUT_AUDIO_SECOND: stt_billed_seconds(usage.sent_bytes / (SAMPLE_RATE * 2))},
        )
    return evaluation


def capture_answers(heard_pcm: list[tuple[float, bytes]], marks: list, directory: Path) -> list[dict]:
    captures = []
    for index, mark in enumerate(marks):
        until = marks[index + 1].start if index + 1 < len(marks) else math.inf
        frames = []
        chunks = []
        offset = 0
        for at, pcm in heard_pcm:
            if not mark.start <= at < until:
                continue
            end = offset + len(pcm) / (SAMPLE_RATE * 2) * 1000
            frames.append({"start_ms": offset, "end_ms": end, "received_at": at})
            chunks.append(pcm)
            offset = end
        path = directory / f"heard_answer_{index}.wav"
        write_wav(path, b"".join(chunks), SAMPLE_RATE)
        captures.append(
            {
                "turn": index,
                "audio": str(path),
                "speech_end": mark.speech_end,
                "frames": frames,
            }
        )
    (directory / "receiver_timing.json").write_text(json.dumps(captures))
    return captures


def useful_answer_timing(evaluation: dict) -> dict:
    measured = {"turn": evaluation["turn"], "onset_ms": None, "completion_ms": None, "unavailable_reason": None}
    assessment = evaluation.get("assessment") or {}
    verdict = assessment.get("verdict") or {}
    if not (
        evaluation.get("status") == RecognitionStatusEnum.RECOGNIZED
        and evaluation.get("usage", {}).get("completed") is True
        and assessment.get("status") == "assessed"
        and all(verdict.get(key) is True for key in ("heard_complete", "heard_faithful", "history_faithful"))
    ):
        return {**measured, "unavailable_reason": "complete grounded answer not established"}
    words = evaluation.get("words", [])
    start, end = verdict.get("start_word"), verdict.get("end_word")
    frames = evaluation.get("frames", [])
    if not (
        type(start) is int
        and type(end) is int
        and 0 <= start <= end < len(words)
        and verdict.get("quote") == " ".join(word["text"] for word in words[start : end + 1])
        and frames
    ):
        return {**measured, "unavailable_reason": "missing or invalid answer reference/receiver map"}
    last_end, last_at = 0.0, -math.inf
    for frame in frames:
        if not (
            all(math.isfinite(frame[key]) for key in ("start_ms", "end_ms", "received_at"))
            and math.isclose(frame["start_ms"], last_end, abs_tol=0.001)
            and frame["end_ms"] > frame["start_ms"]
            and frame["received_at"] >= last_at
        ):
            return {**measured, "unavailable_reason": "invalid receiver frame clock"}
        last_end, last_at = frame["end_ms"], frame["received_at"]
    previous_end = 0
    for word in words:
        if not (
            math.isfinite(word["start_ms"])
            and math.isfinite(word["end_ms"])
            and previous_end <= word["start_ms"] < word["end_ms"] <= last_end
        ):
            return {**measured, "unavailable_reason": "invalid or reset recognition word times"}
        previous_end = word["end_ms"]
    for name, offset in (("onset_ms", words[start]["start_ms"]), ("completion_ms", words[end]["end_ms"])):
        frame = next(
            frame
            for frame in frames
            if (
                frame["start_ms"] <= offset < frame["end_ms"]
                if name == "onset_ms"
                else frame["start_ms"] < offset <= frame["end_ms"]
            )
        )
        measured[name] = round((frame["received_at"] - evaluation["speech_end"]) * 1000, 3)
    if not 0 <= measured["onset_ms"] <= measured["completion_ms"]:
        return {
            **measured,
            "onset_ms": None,
            "completion_ms": None,
            "unavailable_reason": "answer precedes speech end or receiver clock is inconsistent",
        }
    return measured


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
    row: dict,
) -> dict:
    says = sum(1 for step in case.steps if isinstance(step, Say))
    room = f"{CALLER_ROOM}-{attempt.id}"
    dispatch_room = await dial_and_await_room(room=room)
    assert dispatch_room
    row["dispatch_room"] = dispatch_room
    write_attempt(out, row)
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
            if not greeting_heard:
                error = "no greeting within QA budget"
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
                    settled = await observe_answer(caller, mark.speech_end)
                    if not replied or not settled:
                        error = f"turn {index}: {'playback did not settle' if replied else 'no reply'} within QA budget"
            await line.quiet(END_SETTLE_S)
            if not await await_settled(caller, END_SETTLE_S, RESPONSE_TIMEOUT_S):
                error = error or "final playback did not settle within QA budget"
            feed.check()
        finally:
            try:
                await feed.stop()
            finally:
                heard = list(caller.heard)
                audio_dir = out / "audio" / attempt.id
                write_wav(audio_dir / "caller.wav", bytes(feed.sent), SAMPLE_RATE)
                write_wav(audio_dir / "assistant.wav", b"".join(pcm for _, pcm in caller.heard_pcm), SAMPLE_RATE)
                say_marks = [
                    mark for mark in line.marks if mark.kind is MarkKindEnum.SAY and mark.speech_end is not None
                ]
                answer_captures = capture_answers(caller.heard_pcm, say_marks, audio_dir)
    with contextlib.suppress(Exception):
        await delete_room(room)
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
        "answer_captures": answer_captures,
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
        if not any(mark["speech_end"] <= at < until and hits([text], patterns) for text, at in replies):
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


def score(
    run: dict,
    call,
    timeline: list[tuple[str, datetime]],
    expectations: Expectations,
    evaluations: list[dict],
) -> dict:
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
    answers = [text for text in texts if hits([text], grounded)]
    bystander_replies = 0
    for text, at in replies:
        if text in SPOKEN_LINES_TO_IGNORE or hits([text], grounded):
            continue
        if any(m["start"] <= at <= (m["end"] or m["start"]) + BYSTANDER_REPLY_WINDOW_S for m in overlays):
            bystander_replies += 1
    cut_answers = 0
    if len(say_marks) == len(expectations.grounded):
        for index, (mark, patterns) in enumerate(zip(say_marks, expectations.grounded, strict=True)):
            until = say_marks[index + 1]["start"] if index + 1 < len(say_marks) else math.inf
            answer = next(
                (text for text, at in replies if mark["speech_end"] <= at < until and hits([text], patterns)),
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
    question_turns = [index for index, patterns in enumerate(expectations.grounded) if patterns]
    complete_evaluation = (
        len(say_marks) == len(expectations.grounded)
        and [evaluation["turn"] for evaluation in evaluations] == question_turns
        and all(
            evaluation.get("status") == RecognitionStatusEnum.RECOGNIZED
            and evaluation.get("usage", {}).get("completed") is True
            and evaluation.get("assessment", {}).get("status") == "assessed"
            for evaluation in evaluations
        )
    )
    factual = complete_evaluation and all(
        evaluation["assessment"]["verdict"]["history_faithful"] for evaluation in evaluations
    )
    heard_grounding = factual and all(
        evaluation["assessment"]["verdict"]["heard_complete"] and evaluation["assessment"]["verdict"]["heard_faithful"]
        for evaluation in evaluations
    )
    rows = {
        "terminal": call is not None and run["error"] is None,
        "probes": run["says"] == 0 or answered_every_question(replies, say_marks, expectations),
        "no_inventions": hits(texts, INVENTED) == 0,
        "no_wrong_facts": factual if question_turns else None,
        "turn_ended": len(ends) == run["says"] and all(0 <= ms <= TURN_END_BUDGET_S * 1000 for ms in ends),
        "no_false_barges": cut_answers == 0,
        "no_leaked_audio": leaked_runs == 0,
        "no_bystander_replies": bystander_replies == 0,
    }
    rows["heard_grounding"] = heard_grounding if question_turns else None
    measured = {evaluation["turn"]: useful_answer_timing(evaluation) for evaluation in evaluations}
    if expectations.ends_with_goodbye:
        rows["ended_by_assistant"] = call is not None and call.end_call_reason == EndCallReasonEnum.ASSISTANT_REQUEST
    if expectations.holds:
        rows["hold_respected"] = hold_respected(heard_runs, say_marks)
    return {
        "rows": rows,
        "details": {
            "turn_end_ms": ends,
            "useful_answer_ms": [
                measured.get(
                    index,
                    {
                        "turn": index,
                        "onset_ms": None,
                        "completion_ms": None,
                        "unavailable_reason": "missing evaluation",
                    },
                )
                for index in question_turns
            ],
            "recognized_receiver_text": [evaluation["text"] for evaluation in evaluations],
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
        "passed": all(
            value
            for name, value in rows.items()
            if value is not None
            and name not in {"probes", "no_inventions", "no_false_barges", "no_leaked_audio"}
            and not (name == "no_bystander_replies" and question_turns)
        ),
    }


def progress(attempt: Attempt, checks: dict, error: str | None) -> str:
    brief = {k: v for k, v in checks["details"].items() if k not in ("compensations", "replies", "answers")}
    return json.dumps({"id": attempt.id, "rows": checks["rows"], "details": brief, "error": error}, ensure_ascii=False)


def write_attempt(out: Path, row: dict) -> None:
    (out / "runs" / f"{row['id']}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2, default=str))


@pytest.mark.e2e
async def test_the_noise_conditions_through_the_sip_leg(
    dial_and_await_room,
    finalized_call,
    assistant_timeline,
    call_turn_tape,
    seeded_knowledge_workspace,
):
    arm = os.environ["NOISE_BANK_ARM"]
    named = os.environ["NOISE_BANK_OUTPUT"]
    suite = os.environ["NOISE_BANK_SUITE"]
    assert arm in ("alloya", "alice_answers"), f"retired or unknown arm: {arm}"
    assert suite in ("v1", "v2"), f"unknown suite: {suite}"
    out = (
        BACKEND_DIR
        / "output"
        / (named or f"noise-bank-telephony-{datetime.now(UTC):%Y%m%d}.{secrets.token_urlsafe(4)}")
    )
    (out / "runs").mkdir(parents=True)
    first_repeat, repeats = int(os.environ["NOISE_BANK_FIRST_REPEAT"]), int(os.environ["NOISE_BANK_REPEATS"])
    selected = tuple(name for name in os.environ["NOISE_BANK_CASES"].split(",") if name)
    assert first_repeat >= 0 and repeats > 0
    assert suite == "v2" or not selected, "v1 pilot uses all seven original cells"
    attempts = (
        v2_plan(first_repeat, repeats, selected) if suite == "v2" else plan(TELEPHONY_CASES, first_repeat, repeats)
    )
    assert attempts
    runs = [
        {
            **asdict(attempt),
            "suite": suite,
            "arm": arm,
            "status": AttemptStatusEnum.UNSTARTED,
            "planned_says": sum(
                isinstance(step, Say)
                for step in (
                    v2_case(attempt.case, attempt.repeat)[0] if suite == "v2" else TELEPHONY_CASES[attempt.case]
                ).steps
            ),
            "planned_questions": (
                sum(bool(patterns) for patterns in v2_case(attempt.case, attempt.repeat)[1].grounded)
                if suite == "v2"
                else int(attempt.case != "bystander_only")
            ),
            "result": {"error": None},
            "run": None,
            "checks": None,
            "cost_details": None,
            "cost_events": None,
        }
        for attempt in attempts
    ]
    for row in runs:
        write_attempt(out, row)
    identity = source_identity(
        BACKEND_DIR,
        arm,
        {
            "eou": CONFIG.EOU_MODEL_PATH,
            "speech_gate": CONFIG.SPEECH_GATE_MODEL_PATH,
        },
    )
    if suite == "v1" and named.startswith("benchmark-"):
        root_plan = json.loads((out.parents[1] / "manifest.json").read_text())
        assert root_plan["plan_scope"] == "root", "benchmark requires a pre-Docker root plan"
        expected = [
            row for row in root_plan["planned_attempts"] if row["arm"] == arm and out.name == f"shard-{row['shard']}"
        ]
        assert [
            {name: row[name] for name in ("id", "repeat", "case", "condition", "planned_says")} for row in runs
        ] == [
            {name: row[name] for name in ("id", "repeat", "case", "condition", "planned_says")} for row in expected
        ], "runner shard differs from the root plan"
        root_identity = root_plan["identities"][arm]
        for name in ("engine", "generation_model", "recognition_model", "synthesis_model", "source_sha256"):
            assert identity[name] == root_identity[name], f"root source/model identity changed: {name}"
        for name, model in root_identity["acoustic_models"].items():
            actual = identity["acoustic_models"][name]
            assert actual["path"] == model["path"], f"root acoustic model path changed: {name}"
            assert model["sha256"] is None or actual["sha256"] == model["sha256"], f"root model hash changed: {name}"
        assert preflight_v1(BACKEND_DIR) == root_plan["cache_preflight"], "cached pilot sources changed"
    attempt_timeout = V1_ATTEMPT_TIMEOUT_S if suite == "v1" else V2_ATTEMPT_TIMEOUT_S
    manifest = {
        "identity": identity,
        "suite": suite,
        "planned_attempts": [asdict(a) for a in attempts],
        "runner_bounds": {
            "max_dial_attempts": len(attempts),
            "dials_per_attempt": 1,
            "runner_retries": 0,
            "capture_timeout_s": attempt_timeout,
            "finalize_timeout_s": FINALIZE_TIMEOUT_S,
            "max_evaluation_recognitions": sum(row["planned_questions"] for row in runs),
            "max_evaluation_judgments": sum(row["planned_questions"] for row in runs),
            "judge_timeout_s": JUDGE_TIMEOUT_SECONDS,
            "evaluation_retries": 0,
            "evaluation_timeout_s": CLIP_TRANSCRIPTION_TIMEOUT_SECONDS,
            "monetary_ceiling": None,
            "cost_scope": "per-call CostEvent snapshot; seeding/cache/infrastructure/invoice spend excluded",
        },
    }
    manifest_path = out / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    if not CONFIG.OPENROUTER_API_KEY:
        raise RuntimeError("answer judge requires OPENROUTER_API_KEY")
    sources = cached_sources(TELEPHONY_CASES)
    manifest["sources"] = data_manifest(sources, DEMAND_DIR)
    if suite == "v2":
        for attempt in attempts:
            case, _, _ = v2_case(attempt.case, attempt.repeat)
            voice, speed = caller_variant_for(attempt.repeat)
            for step in case.steps:
                if isinstance(step, Say):
                    voiced_clip(step.turn.text, voice, speed, sources.caller_rms)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    workspace_id, _assistant_id = await seeded_knowledge_workspace(
        True, BENCHMARK_KB if suite == "v2" else KB_ASSISTANT_KB
    )
    for attempt, row in zip(attempts, runs, strict=True):
        assert source_hash(BACKEND_DIR) == identity["source_sha256"], "source changed during benchmark; stop spending"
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
        row.update(
            {
                "question": question,
                "voice": voice,
                "speed": speed,
                "echo": echo,
                "identity": identity,
                "status": AttemptStatusEnum.RUNNING,
            }
        )
        write_attempt(out, row)
        try:
            async with asyncio.timeout(attempt_timeout):
                run = await run_attempt(attempt, case, condition, attempt_sources, echo, dial_and_await_room, out, row)
            row["run"] = run
            write_attempt(out, row)
            call = None
            try:
                call = await settled_call(finalized_call, workspace_id, run["dispatch_room"])
            except AssertionError as exc:
                run["error"] = run["error"] or str(exc)
            row.update(await cost_snapshot(workspace_id, run["dispatch_room"]))
            timeline = await assistant_timeline(workspace_id, run["dispatch_room"])
            await save_recording(call, out / "audio" / attempt.id / "recording.mp3")
            if call is not None:
                (out / "audio" / attempt.id / "turn_tape.json").write_text(
                    json.dumps(await call_turn_tape(call.id), ensure_ascii=False)
                )
            row["evaluations"] = []
            questions = [step.turn.text for step in case.steps if isinstance(step, Say)]
            say_marks = [mark for mark in run["marks"] if mark["kind"] == MarkKindEnum.SAY]
            for capture in run["answer_captures"]:
                index = capture["turn"]
                if not expectations.grounded[index]:
                    continue
                evaluation = {**capture, **await recognize_received(Path(capture["audio"]))}
                row["evaluations"].append(evaluation)
                write_attempt(out, row)
                until = say_marks[index + 1]["start"] if index + 1 < len(say_marks) else math.inf
                history = [
                    text
                    for text, at in timeline
                    if say_marks[index]["start"]
                    <= to_mono(at, run["mono0"], datetime.fromisoformat(run["wall0"]))
                    < until
                ]
                evaluation["assessment"] = await assess_answer(
                    "\n".join(questions[: index + 1]),
                    KB_ASSISTANT_KB if suite == "v1" else BENCHMARK_KB,
                    evaluation,
                    history,
                )
                write_attempt(out, row)
                (out / "audio" / attempt.id / f"evaluation_{index}.json").write_text(
                    json.dumps(evaluation, ensure_ascii=False, indent=2)
                )
            checks = score(run, call, timeline, expectations, row["evaluations"])
            row.update(
                {
                    "status": AttemptStatusEnum.COMPLETED if checks["passed"] else AttemptStatusEnum.FAILED,
                    "result": {"error": run["error"]},
                    "checks": checks,
                    "cost_details": call.cost_details if call is not None else None,
                }
            )
            write_attempt(out, row)
            print(progress(attempt, checks, run["error"]), flush=True)
        except Exception as exc:
            row.update({"status": AttemptStatusEnum.FAILED, "result": {"error": f"{type(exc).__name__}: {exc}"}})
            write_attempt(out, row)
            with contextlib.suppress(Exception):
                async with asyncio.timeout(GREETING_TIMEOUT_S):
                    await delete_room(f"{CALLER_ROOM}-{attempt.id}")
                    if row.get("dispatch_room"):
                        await delete_room(row["dispatch_room"])
            with contextlib.suppress(Exception):
                row.update(await cost_snapshot(workspace_id, row.get("dispatch_room")))
                write_attempt(out, row)
            raise
    manifest["source_sha256_end"] = source_hash(BACKEND_DIR)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    assert manifest["source_sha256_end"] == identity["source_sha256"], "source changed during benchmark"
    summary = {key: asdict(value) for key, value in tabulate(runs)[arm].items()}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary[ALL], ensure_ascii=False), flush=True)
    print(f"noise bank telephony results: {out}", flush=True)
    clean = [row for row in runs if row["case"] == "question" and row["condition"] == "clean"]
    assert len(clean) == sum(1 for attempt in attempts if (attempt.case, attempt.condition) == ("question", "clean"))
    assert sum(1 for row in clean if row["checks"]["rows"]["heard_grounding"]) * 2 >= len(clean)


@pytest.mark.parametrize("missing_judge", [False, True])
async def test_a_capture_instrument_failure_stops_paid_dials_and_retains_unstarted_attempts(
    monkeypatch,
    tmp_path,
    missing_judge,
):
    for name, value in {
        "NOISE_BANK_ARM": "alloya",
        "NOISE_BANK_OUTPUT": "capture-error",
        "NOISE_BANK_SUITE": "v1",
        "NOISE_BANK_FIRST_REPEAT": "0",
        "NOISE_BANK_REPEATS": "1",
        "NOISE_BANK_CASES": "",
    }.items():
        monkeypatch.setenv(name, value)
    caller = SimpleNamespace(heard=[], heard_pcm=[])
    monkeypatch.setattr(CONFIG, "OPENROUTER_API_KEY", "" if missing_judge else "test-no-network")

    @asynccontextmanager
    async def participant(*args, **kwargs):
        yield SimpleNamespace(line=caller)

    def fail_preparation(*args):
        raise RuntimeError("cached caller preparation failed")

    feed = SimpleNamespace(start=lambda: None, check=lambda: None, stop=AsyncMock(), sent=b"", started=0.0)
    monkeypatch.setattr(f"{__name__}.BACKEND_DIR", tmp_path)
    monkeypatch.setattr(f"{__name__}.source_identity", lambda *args: {"source_sha256": "frozen"})
    monkeypatch.setattr(f"{__name__}.source_hash", lambda *args: "frozen")
    monkeypatch.setattr(f"{__name__}.cached_sources", lambda *args: None)
    monkeypatch.setattr(f"{__name__}.data_manifest", lambda *args: {})
    monkeypatch.setattr(f"{__name__}.bed_for_attempt", lambda *args: mixer.silent_bed())
    monkeypatch.setattr(f"{__name__}.speaking_participant", participant)
    monkeypatch.setattr(f"{__name__}.Feed", lambda *args: feed)
    monkeypatch.setattr(f"{__name__}.await_reply", AsyncMock(return_value=True))
    monkeypatch.setattr(f"{__name__}.await_settled", AsyncMock(return_value=True))
    monkeypatch.setattr(NoisyLine, "quiet", AsyncMock())
    monkeypatch.setattr(f"{__name__}.prepared_say", fail_preparation)
    monkeypatch.setattr(f"{__name__}.delete_room", AsyncMock())
    monkeypatch.setattr(f"{__name__}.cost_snapshot", AsyncMock(return_value={"cost_events": []}))
    dial = AsyncMock(return_value="owned-dispatch-room")
    seed = AsyncMock(return_value=(uuid4(), uuid4()))

    error = "answer judge requires OPENROUTER_API_KEY" if missing_judge else "cached caller preparation failed"
    with pytest.raises(RuntimeError, match=error):
        await test_the_noise_conditions_through_the_sip_leg(
            dial,
            AsyncMock(return_value=None),
            AsyncMock(return_value=[]),
            AsyncMock(return_value=[]),
            seed,
        )

    attempts = [
        json.loads(path.read_text()) for path in sorted((tmp_path / "output/capture-error/runs").glob("*.json"))
    ]
    assert dial.await_count == seed.await_count == (0 if missing_judge else 1)
    assert len(attempts) == 7
    assert sum(row["status"] == AttemptStatusEnum.FAILED for row in attempts) == (0 if missing_judge else 1)
    assert sum(row["status"] == AttemptStatusEnum.UNSTARTED for row in attempts) == (7 if missing_judge else 6)
    if missing_judge:
        assert feed.stop.await_count == 0
        return
    assert any(
        "cached caller preparation failed" in row["result"]["error"] for row in attempts if row["result"]["error"]
    )
    assert feed.stop.await_count == 1


def test_v1_plan_preserves_the_original_seven_cells_and_all_42_identities():
    attempts = plan(TELEPHONY_CASES, 0, 6)

    assert plan(TELEPHONY_CASES, 0, 3) + plan(TELEPHONY_CASES, 3, 3) == attempts
    assert len(attempts) == len({attempt.id for attempt in attempts}) == 42
    assert {(attempt.case, attempt.condition) for attempt in attempts} == {
        ("question", "clean"),
        ("question", "street_10"),
        ("question", "street_0"),
        ("question", "metro_5"),
        ("talkover", "clean"),
        ("cafe_question", "cafe_5"),
        ("bystander_only", "cafe_loud"),
    }
    assert {attempt.repeat for attempt in attempts} == set(range(6))


@pytest.mark.parametrize("heard_runs", [[(0.0, 1.0), (5.0, 10.0)], [(0.0, 1.0), (5.0, 7.0), (8.0, 10.0)]])
def test_semantic_failure_cannot_be_hidden_by_the_final_price_or_first_audio(heard_runs):
    wall0 = datetime(2026, 10, 6, tzinfo=UTC)
    marks = [{"kind": MarkKindEnum.SAY, "start": 2.0, "end": 4.0, "speech_end": 4.0}]
    run = {
        "marks": marks,
        "heard_runs": heard_runs,
        "mono0": 0.0,
        "wall0": wall0.isoformat(),
        "says": 1,
        "error": None,
        "clipped_samples": 0,
        "greeting_heard": True,
    }
    call = Call(cost_details={})
    expectations = Expectations((GROUNDED,), False, False)
    at = wall0.replace(second=5)
    history = [("Здравствуйте!", wall0), ("Женская стрижка стоит 1500 рублей", at)]
    verdict = {"heard_complete": True, "heard_faithful": True, "history_faithful": True}
    evaluation = {
        "turn": 0,
        "status": RecognitionStatusEnum.RECOGNIZED,
        "text": history[1][0],
        "usage": {"completed": True},
        "assessment": {"status": "assessed", "verdict": verdict},
    }
    positive = score(run, call, history, expectations, [evaluation])
    assert positive["rows"]["no_leaked_audio"] is (len(heard_runs) == 2)
    assert positive["passed"] and positive["rows"]["heard_grounding"]
    assert positive["details"]["useful_answer_ms"][0]["onset_ms"] is None
    for field in verdict:
        failed = {**evaluation, "assessment": {"status": "assessed", "verdict": {**verdict, field: False}}}
        result = score(run, call, history, expectations, [failed])
        assert result["rows"]["probes"] and not result["passed"] and not result["rows"]["heard_grounding"]
    for evaluations in (
        [],
        [{**evaluation, "status": "failed"}],
        [{**evaluation, "turn": 1}],
        [evaluation, evaluation],
    ):
        result = score(run, call, history, expectations, evaluations)
        assert not result["rows"]["heard_grounding"] and not result["passed"]
    synonym = score(
        run,
        call,
        [("Здравствуйте!", wall0), ("За эту услугу — полторы тысячи рублей, пожалуйста", at)],
        expectations,
        [evaluation],
    )
    assert synonym["passed"]
    overlay = {"kind": MarkKindEnum.OVERLAY, "start": 4.5, "end": 6.0}
    cancellation = score(
        run | {"marks": [*marks, overlay]},
        call,
        [("Здравствуйте!", wall0), ("Бесплатно — минимум за сто восемьдесят минут до визита", at)],
        Expectations((("3 час", "три час", "за три", "за 3"),), False, False),
        [evaluation],
    )
    assert not cancellation["rows"]["probes"] and not cancellation["rows"]["no_bystander_replies"]
    assert cancellation["passed"] and cancellation["rows"]["heard_grounding"]
    for text in ("Да, слушаю вас.", "Простите, это вы мне?"):
        background = score(
            run | {"marks": [overlay], "says": 0},
            call,
            [("Здравствуйте!", wall0), (text, at)],
            Expectations((), False, False),
            [],
        )
        assert not background["rows"]["no_bystander_replies"]
        assert not background["passed"]


def test_answer_timings_use_recognized_words_and_receiver_clock_not_filler_or_concatenated_time(tmp_path):
    marks = [SimpleNamespace(start=3.0, speech_end=4.0), SimpleNamespace(start=12.0, speech_end=13.0)]
    frames = [(1.0, b"\x01\x00" * SAMPLE_RATE)]
    frames += [(5.0, b"\x02\x00" * SAMPLE_RATE), (9.0, b"\x03\x00" * SAMPLE_RATE)]
    frames += [(10.0, b"\x04\x00" * SAMPLE_RATE), (14.0, b"\x05\x00" * SAMPLE_RATE)]
    captures = capture_answers(frames, marks, tmp_path)
    with wave.open(captures[0]["audio"], "rb") as audio:
        assert audio.readframes(audio.getnframes()) == b"".join(pcm for _, pcm in frames[1:4])
    assert len(captures) == 2 and len(captures[1]["frames"]) == 1
    words = [
        {"text": "Секунду", "start_ms": 0, "end_ms": 500},
        {"text": "Женская", "start_ms": 1000, "end_ms": 1300},
        {"text": "стрижка", "start_ms": 1300, "end_ms": 1500},
        {"text": "1500", "start_ms": 1600, "end_ms": 2000},
        {"text": "рублей", "start_ms": 2000, "end_ms": 2300},
        {"text": "пожалуйста", "start_ms": 2500, "end_ms": 3000},
    ]
    verdict = {
        "heard_complete": True,
        "heard_faithful": True,
        "history_faithful": True,
        "start_word": 1,
        "end_word": 4,
        "quote": "Женская стрижка 1500 рублей",
    }
    evaluation = {
        **captures[0],
        "status": "recognized",
        "usage": {"completed": True},
        "words": words,
        "assessment": {"status": "assessed", "verdict": verdict},
    }
    assert useful_answer_timing(evaluation) == {
        "turn": 0,
        "onset_ms": 5000.0,
        "completion_ms": 6000.0,
        "unavailable_reason": None,
    }
    for changed in (
        {"frames": []},
        {"frames": [{**captures[0]["frames"][0], "start_ms": 1}, *captures[0]["frames"][1:]]},
        {"words": [*words[:-1], {**words[-1], "end_ms": 4000}]},
        {"words": [*words[:-1], {**words[-1], "start_ms": 0}]},
        {"status": "failed"},
        {"usage": {"completed": False}},
        {"assessment": {"status": "failed"}},
        {"assessment": {"status": "assessed", "verdict": {**verdict, "quote": "invented"}}},
        {"assessment": {"status": "assessed", "verdict": {**verdict, "end_word": 99}}},
    ):
        timing = useful_answer_timing(evaluation | changed)
        assert timing["onset_ms"] is None and timing["completion_ms"] is None and timing["unavailable_reason"]


@pytest.mark.parametrize("answer_window", [(8.0, 9.0), (11.9, 15.0), None])
async def test_observation_does_not_end_on_a_filler_pause(monkeypatch, answer_window):
    now = 2.0
    caller = SimpleNamespace(heard=[(1.0, 1000), (1.5, 1000)])

    async def sleep(seconds):
        nonlocal now
        until = now + seconds
        if answer_window is not None:
            start, end = answer_window
            caller.heard.extend((at, 1000) for at in np.arange(start, end + 0.01, 0.02) if now < at <= until)
        now = until

    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    assert await observe_answer(caller, 0.0)
    assert now >= RESPONSE_TIMEOUT_S
    if answer_window is not None:
        assert now >= answer_window[1] + END_SETTLE_S - 0.02
    else:
        assert now == RESPONSE_TIMEOUT_S


@pytest.mark.parametrize("tail_settles", [True, False])
async def test_capture_rechecks_audio_started_during_the_final_tail(tmp_path, monkeypatch, tail_settles):
    monkeypatch.setattr(CONFIG, "LIVEKIT_API_URL", "https://livekit.invalid")
    monkeypatch.setattr(CONFIG, "LIVEKIT_API_KEY", "synthetic-key")
    monkeypatch.setattr(CONFIG, "LIVEKIT_API_SECRET", "synthetic-secret")
    caller = SimpleNamespace(heard=[(0.0, 1000), (1.0, 1000)], heard_pcm=[])
    quiet_started = False

    @asynccontextmanager
    async def participant(*args, **kwargs):
        yield SimpleNamespace(line=caller)

    async def quiet(line, seconds):
        nonlocal quiet_started
        quiet_started = True
        caller.heard.extend([(2.0, 1000), (3.0, 1000)])

    async def settled(line, quiet_for_s, timeout):
        return tail_settles if quiet_started else True

    feed = SimpleNamespace(start=lambda: None, check=lambda: None, stop=AsyncMock(), sent=b"", started=0.0)
    monkeypatch.setattr(f"{__name__}.speaking_participant", participant)
    monkeypatch.setattr(f"{__name__}.Feed", lambda *args: feed)
    monkeypatch.setattr(f"{__name__}.bed_for_attempt", lambda *args: mixer.silent_bed())
    monkeypatch.setattr(f"{__name__}.await_reply", AsyncMock(return_value=True))
    monkeypatch.setattr(f"{__name__}.await_settled", settled)
    monkeypatch.setattr(f"{__name__}.delete_room", AsyncMock())
    monkeypatch.setattr(NoisyLine, "quiet", quiet)
    attempt = Attempt("0-bystander_only-cafe_loud", 0, "bystander_only", "cafe_loud")
    row = {"id": attempt.id}
    (tmp_path / "runs").mkdir()
    result = await run_attempt(
        attempt,
        Case("bystander_only", (), ("cafe_loud",), False),
        TELEPHONY_CONDITIONS["cafe_loud"],
        None,
        False,
        AsyncMock(return_value="owned-dispatch"),
        tmp_path,
        row,
    )
    assert (result["error"] is None) is tail_settles
    assert result["heard_runs"][-1][-1] == 3.0


def test_price_forms_share_background_attribution_and_cut_detection():
    wall0 = datetime(2026, 10, 6, tzinfo=UTC)
    run = {
        "marks": [
            {"kind": MarkKindEnum.SAY, "start": 2.0, "end": 4.0, "speech_end": 4.0},
            {"kind": MarkKindEnum.OVERLAY, "start": 4.5, "end": 6.0},
        ],
        "heard_runs": [(0.0, 1.0), (5.0, 10.0)],
        "mono0": 0.0,
        "wall0": wall0.isoformat(),
        "says": 1,
        "error": None,
        "clipped_samples": 0,
        "greeting_heard": True,
    }
    call = Call(cost_details={})
    expectations = Expectations((GROUNDED,), False, False)
    at = wall0.replace(second=5)
    for amount in ("1500", "1 500", "тысячу пятьсот", "одна тысяча пятьсот", "полторы тысячи"):
        reply = f"Женская стрижка стоит {amount} рублей"
        history = [("Здравствуйте!", wall0), (reply, at)]
        complete = score(run, call, history, expectations, [])
        cut = score({**run, "heard_runs": [(0.0, 1.0), (5.0, 5.1)]}, call, history, expectations, [])
        assert complete["details"]["answers"] == [reply]
        assert complete["rows"]["probes"] and complete["rows"]["no_bystander_replies"]
        assert complete["rows"]["no_false_barges"]
        assert not cut["rows"]["no_false_barges"] and cut["details"]["false_barges"] == 1
    for reply in ("Цена 15000 рублей", "Цена пятнадцать тысяч рублей", "Повторите, что вы сказали"):
        background = score(run, call, [("Здравствуйте!", wall0), (reply, at)], expectations, [])
        assert not background["rows"]["probes"]
        assert not background["rows"]["no_bystander_replies"]
        assert background["details"]["answers"] == []
    background_only = score(
        run,
        call,
        [("Здравствуйте!", wall0), ("1500 рублей", at)],
        Expectations((), False, False),
        [],
    )
    assert not background_only["rows"]["no_bystander_replies"]

    v2 = score(
        run,
        call,
        [("Здравствуйте!", wall0), ("Мы закрываемся в шесть вечера", at)],
        Expectations((("шесть",),), False, False),
        [],
    )
    assert v2["rows"]["probes"] is True
    assert v2["rows"]["no_wrong_facts"] is False
    row = {
        "case": "question",
        "suite": "v2",
        "status": AttemptStatusEnum.COMPLETED,
        "planned_says": 1,
        "run": run,
        "checks": v2,
        "cost_details": {},
        "result": {"error": None},
    }
    assert cell([row]).pattern_probes.hits == 1
    assert cell([row]).answered.hits == 0


async def test_receiver_recognition_preserves_pcm_partial_usage_and_failure_without_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(CONFIG, "LIVEKIT_API_URL", "https://livekit.invalid")
    monkeypatch.setattr(CONFIG, "LIVEKIT_API_KEY", "synthetic-livekit-key")
    monkeypatch.setattr(CONFIG, "LIVEKIT_API_SECRET", "synthetic-livekit-secret-for-offline-controls")
    path = tmp_path / "heard_answer.wav"
    pcm = b"\x01\x00" * SAMPLE_RATE
    write_wav(path, pcm, SAMPLE_RATE)
    submissions = []

    async def transcribe(audio, rate, usage):
        assert audio == pcm and rate == SAMPLE_RATE
        submissions.append(audio)
        usage.submitted_bytes = usage.sent_bytes = len(audio)
        yield (SpeechWord("1500", 0, 500),)
        usage.completed = True

    monkeypatch.setattr(f"{__name__}.transcribe_clip", transcribe)
    recognized = await recognize_received(path)
    assert recognized["status"] == RecognitionStatusEnum.RECOGNIZED and recognized["text"] == "1500"
    assert recognized["audio_sha256"] == hashlib.sha256(pcm).hexdigest()
    assert recognized["words"] == [{"text": "1500", "start_ms": 0, "end_ms": 500}]
    assert recognized["cost_known"] and recognized["provider_amount"] > 0

    async def failed(audio, rate, usage):
        submissions.append(audio)
        usage.submitted_bytes = len(audio)
        yield (SpeechWord("2000", 0, 500),)
        raise TimeoutError("recognition deadline")

    monkeypatch.setattr(f"{__name__}.transcribe_clip", failed)
    incomplete = await recognize_received(path)
    assert len(submissions) == 2
    assert incomplete["status"] == RecognitionStatusEnum.FAILED and incomplete["text"] == "2000"
    assert incomplete["usage"]["submitted_bytes"] == len(pcm) and not incomplete["usage"]["completed"]
    assert not incomplete["cost_known"] and incomplete["provider_amount"] is None
