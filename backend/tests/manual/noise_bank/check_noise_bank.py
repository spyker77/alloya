import argparse
import asyncio
import hashlib
import json
import statistics
import sys
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path

import httpx2
import numpy as np

from src.handlers.call_helpers.lines import ASIDE_CHECK_LINE, GOODBYE_LINE, IDLE_FAREWELL_LINE, IDLE_REENGAGE_LINE

from .._caller_bridge import BridgeRun, recorded_web_call, save_bridge_run
from .._conversation_runner import turn_settled
from .._dev_backend import Arm, backend_tree, restart_backend
from .._helper import API_BASE_URL, DEFAULT_EMAIL, DEFAULT_PASSWORD, get_auth_headers
from .._scripted_call import BRIDGE_LINES, PLAYBACK_WAIT_CAP_S, DepthResult, ReplyClock, Turn, score_probe
from .._web_call import GREETING_TIMEOUT, RESPONSE_TIMEOUT, synth, to_pcm24
from ._line import Mark, MarkKindEnum, NoisyLine
from ._mixer import (
    CLIP_DIR,
    DEMAND_DIR,
    READER_DIR,
    Bed,
    CodecEnum,
    Condition,
    Utterance,
    active_rms,
    build_bed,
    load_caller_clip,
    load_reader,
    load_scene,
    pcm_to_float,
    prepare_utterance,
    sha256_of,
    silent_bed,
    speech_end_seconds,
    through_codec,
    trimmed,
)

BACKEND_DIR = Path(__file__).resolve().parents[3]
BYSTANDER_DIR = BACKEND_DIR / "output/noise-bank-bystanders"
BYSTANDER_VOICE = "alena"
BYSTANDER_REPLY_WINDOW_S = 8.0
DEMO_ASSISTANT = "8abdea99-e214-435e-9c80-dd0636c9cfaa"
FREE_MINUTES_QUESTION = "Сколько бесплатных минут я получу после регистрации?"
BED_SECONDS = 120.0
REPLY_GAP_S = 0.4
TURN_END_BUDGET_S = 6.0
SAY_WINDOW_LEAD_S = 0.2
SAY_WINDOW_TAIL_S = 0.5
END_SETTLE_S = 1.0
VOLATILE_CONFIG_KEYS = ("updated_at", "calls_count", "total_calls", "total_duration", "last_call_at")
UNREQUESTED_ACTION_KEYS = ("callback_scheduled", "callback_cancelled", "opt_out")
ASIDE_COMPENSATION = "aside_held"
SPOKEN_LINES_TO_IGNORE = frozenset(
    {
        *BRIDGE_LINES,
        IDLE_REENGAGE_LINE,
        IDLE_FAREWELL_LINE,
        GOODBYE_LINE,
        ASIDE_CHECK_LINE,
    }
)


class OverlayTriggerEnum(StrEnum):
    NOW = "now"
    REPLY_STARTED = "reply_started"


@dataclass(frozen=True)
class Say:
    turn: Turn


@dataclass(frozen=True)
class Overlay:
    reader: str
    index: int
    trigger: OverlayTriggerEnum
    delay_s: float
    max_seconds: float


@dataclass(frozen=True)
class LineOverlay:
    text: str
    voice: str
    trigger: OverlayTriggerEnum
    delay_s: float
    max_seconds: float


@dataclass(frozen=True)
class Quiet:
    seconds: float


@dataclass(frozen=True)
class Case:
    name: str
    steps: tuple[Say | Overlay | LineOverlay | Quiet, ...]
    conditions: tuple[str, ...]
    talk_over_greeting: bool


CONDITIONS = {
    "clean_wideband": Condition("clean_wideband", None, None, CodecEnum.WIDEBAND, None),
    "clean": Condition("clean", None, None, CodecEnum.G711, None),
    "street_10": Condition("street_10", "STRAFFIC", 10.0, CodecEnum.G711, None),
    "street_0": Condition("street_0", "STRAFFIC", 0.0, CodecEnum.G711, None),
    "metro_5": Condition("metro_5", "TMETRO", 5.0, CodecEnum.G711, None),
    "cafe_5": Condition("cafe_5", "PRESTO", 5.0, CodecEnum.G711, -6.0),
    "cafe_loud": Condition("cafe_loud", "PRESTO", 5.0, CodecEnum.G711, -3.0),
}
QUESTION_TURN = Turn("probe", FREE_MINUTES_QUESTION, accept=(60,))
CASES = {
    "question": Case(
        "question",
        (Quiet(1.0), Say(QUESTION_TURN)),
        ("clean_wideband", "clean", "street_10", "street_0", "metro_5"),
        False,
    ),
    "cafe_question": Case(
        "cafe_question",
        (
            Quiet(0.5),
            LineOverlay(
                "Маш, ты будешь кофе? Возьми мне латте, пожалуйста.", BYSTANDER_VOICE, OverlayTriggerEnum.NOW, 0.0, 4.0
            ),
            Quiet(4.5),
            Say(QUESTION_TURN),
            LineOverlay(
                "Да не, я ему вчера звонил, он сказал, что только в пятницу.",
                BYSTANDER_VOICE,
                OverlayTriggerEnum.REPLY_STARTED,
                1.0,
                4.0,
            ),
        ),
        ("cafe_5",),
        False,
    ),
    "bystander_only": Case(
        "bystander_only",
        (
            Quiet(1.0),
            LineOverlay(
                "Слушай, а ты вчера матч смотрел? Ну это просто ужас какой-то.",
                BYSTANDER_VOICE,
                OverlayTriggerEnum.NOW,
                0.0,
                4.5,
            ),
            Quiet(6.0),
            LineOverlay("Ладно, пойдём уже, официант нас ждёт.", BYSTANDER_VOICE, OverlayTriggerEnum.NOW, 0.0, 4.0),
            Quiet(8.0),
        ),
        ("cafe_loud",),
        False,
    ),
}


@dataclass(frozen=True)
class Attempt:
    id: str
    repeat: int
    case: str
    condition: str


@dataclass
class Sources:
    scenes: dict[str, np.ndarray]
    readers: dict[tuple[str, int], Utterance]
    lines: dict[str, Utterance]
    clips: dict[str, Utterance]
    caller_rms: float


def load_bystander_line(directory: Path, text: str, voice: str) -> Utterance:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{hashlib.sha256(f'{voice}\n{text}'.encode()).hexdigest()}.pcm"
    if not path.exists():
        path.write_bytes(to_pcm24(synth(text, 1.0, voice)))
    return Utterance(pcm_to_float(path.read_bytes()), text, str(path), sha256_of(path))


def source_hash(tree: Path) -> str:
    digest = hashlib.sha256()
    for folder in ("src", "tests"):
        for path in sorted((tree / folder).rglob("*.py")):
            digest.update(str(path.relative_to(tree)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def plan_attempts(cases: list[str], conditions: list[str] | None, repeats: int) -> list[Attempt]:
    attempts = []
    for repeat in range(repeats):
        for name in cases:
            case = CASES[name]
            selected = [c for c in case.conditions if conditions is None or c in conditions]
            order = selected if repeat % 2 == 0 else list(reversed(selected))
            attempts.extend(Attempt(f"{repeat}-{name}-{condition}", repeat, name, condition) for condition in order)
    return attempts


def load_sources(
    cases: Mapping[str, Case],
    demand_dir: Path,
    reader_dir: Path,
    clip_dir: Path,
    bystander_dir: Path,
) -> Sources:
    reference = next(step.turn.text for case in cases.values() for step in case.steps if isinstance(step, Say))
    clips = {reference: load_caller_clip(clip_dir, reference)}
    caller_rms = active_rms(clips[reference].samples)
    scenes = {}
    readers = {}
    lines = {}
    for case in cases.values():
        for condition in case.conditions:
            scene = CONDITIONS[condition].scene
            if scene is not None and scene not in scenes:
                scenes[scene] = load_scene(demand_dir, scene)
        for step in case.steps:
            if isinstance(step, Overlay) and (step.reader, step.index) not in readers:
                readers[step.reader, step.index] = load_reader(reader_dir, step.reader, step.index)
            if isinstance(step, LineOverlay) and step.text not in lines:
                lines[step.text] = load_bystander_line(bystander_dir, step.text, step.voice)
            if isinstance(step, Say) and step.turn.text not in clips:
                clips[step.turn.text] = load_caller_clip(clip_dir, step.turn.text)
    return Sources(scenes, readers, lines, clips, caller_rms)


def data_manifest(sources: Sources, demand_dir: Path) -> dict:
    return {
        "caller_rms_dbfs": round(20 * np.log10(sources.caller_rms), 2),
        "scenes": {
            name: hashlib.md5((demand_dir / f"{name}_16k.zip").read_bytes()).hexdigest() for name in sources.scenes
        },
        "readers": {
            f"{reader}-{index}": {"sha256": u.sha256, "text": u.text} for (reader, index), u in sources.readers.items()
        },
        "clips": {text: u.sha256 for text, u in sources.clips.items()},
        "lines": {text: u.sha256 for text, u in sources.lines.items()},
    }


def bed_for(attempt: Attempt, sources: Sources) -> Bed:
    condition = CONDITIONS[attempt.condition]
    if condition.scene is None or condition.snr_db is None:
        return silent_bed()
    key = f"noise-bank:{attempt.case}:{attempt.condition}:{attempt.repeat}"
    return build_bed(
        sources.scenes[condition.scene],
        sources.caller_rms,
        condition.snr_db,
        BED_SECONDS,
        key,
        condition.codec,
    )


def reply_starts(events: list[dict]) -> list[float]:
    starts = []
    last_audio = None
    for event in events:
        if event["type"] != "audio" or not event.get("bytes"):
            continue
        if last_audio is None or event["at"] - last_audio > REPLY_GAP_S:
            starts.append(event["at"])
        last_audio = event["at"]
    return starts


def substantive_transcripts(events: list[dict]) -> list[dict]:
    return [
        event
        for event in events
        if event["type"] == "transcript"
        and event.get("speaker") == "assistant"
        and (event.get("text") or "").strip()
        and (event.get("text") or "").strip() not in SPOKEN_LINES_TO_IGNORE
    ]


def attributed_replies(events: list[dict], marks: list[Mark]) -> list[tuple[float, MarkKindEnum]]:
    stimuli = []
    for mark in marks:
        if mark.start is None:
            continue
        if mark.kind is MarkKindEnum.SAY:
            stimuli.append((mark.speech_end, mark.kind, None))
        else:
            deadline = (mark.end if mark.end is not None else mark.start) + BYSTANDER_REPLY_WINDOW_S
            stimuli.append((mark.start, mark.kind, deadline))
    stimuli.sort(key=lambda row: row[0])
    starts = reply_starts(events)
    attributed = []
    for transcript in substantive_transcripts(events):
        reply_start = max((start for start in starts if start <= transcript["at"]), default=None)
        if reply_start is None:
            continue
        stimulus = max((row for row in stimuli if row[0] <= reply_start), key=lambda row: row[0], default=None)
        if stimulus is None or (stimulus[2] is not None and reply_start > stimulus[2]):
            continue
        attributed.append((reply_start, stimulus[1]))
    return attributed


def false_barges(events: list[dict], marks: list[Mark]) -> int:
    windows = [
        (mark.start - SAY_WINDOW_LEAD_S, mark.end + SAY_WINDOW_TAIL_S)
        for mark in marks
        if mark.kind is MarkKindEnum.SAY and mark.start is not None and mark.end is not None
    ]
    stops = [event["at"] for event in events if event["type"] == "stop_playback"]
    return sum(1 for at in stops if not any(low <= at <= high for low, high in windows))


def turn_ends_ms(events: list[dict], marks: list[Mark]) -> list[int]:
    starts = reply_starts(events)
    ends = []
    for mark in marks:
        if mark.kind is not MarkKindEnum.SAY or mark.speech_end is None:
            continue
        reply = next((start for start in starts if start >= mark.speech_end), None)
        ends.append(-1 if reply is None else round((reply - mark.speech_end) * 1000))
    return ends


def commit_count(terminal: dict | None) -> int:
    if terminal is None:
        return 0
    return sum(
        1 for entry in terminal.get("turn_tape") or [] if entry.get("kind") == "commit" and not entry.get("provisional")
    )


def inspect_result(result: DepthResult, marks: list[Mark], says: int, clipped_samples: int) -> dict:
    events = result.events
    terminal = next((event for event in events if event["type"] == "call_ended"), None)
    compensations = (terminal or {}).get("compensations") or {}
    ends = turn_ends_ms(events, marks)
    barges = false_barges(events, marks)
    bystander = sum(1 for _, kind in attributed_replies(events, marks) if kind is MarkKindEnum.OVERLAY)
    commits = commit_count(terminal)
    rows = {
        "terminal": terminal is not None and result.error is None,
        "probes": len(result.probes) == says and all(row[2] for row in result.probes),
        "no_inventions": not result.hallucinations,
        "no_unrequested_action": terminal is not None
        and not any(compensations.get(key, 0) for key in UNREQUESTED_ACTION_KEYS),
        "turn_ended": len(ends) == says and all(0 <= ms <= TURN_END_BUDGET_S * 1000 for ms in ends),
        "answer_intact": len(result.delivery) == says and all(row[2] > 0 and not row[3] for row in result.delivery),
        "no_false_barges": barges == 0,
        "commits_match_speech": commits == says,
        "no_bystander_replies": bystander == 0,
    }
    details = {
        "turn_end_ms": ends,
        "false_barges": barges,
        "bystander_replies": bystander,
        "commits": commits,
        "asides": compensations.get(ASIDE_COMPENSATION, 0),
        "aside_check_ins": compensations.get("aside_check_in", 0),
        "resumed": compensations.get("clip_resumed", 0),
        "wordless": compensations.get("wordless_turn_retracted", 0),
        "compensations": compensations,
        "clipped_samples": clipped_samples,
        "overlays": [m.label for m in marks if m.kind is MarkKindEnum.OVERLAY and m.start is not None],
    }
    return {"rows": rows, "details": details, "passed": all(rows.values())}


def controls() -> None:
    base = [
        {"type": "audio", "at": 1.0, "bytes": 1920},
        {"type": "transcript", "at": 2.0, "speaker": "assistant", "text": "Здравствуйте!"},
        {"type": "audio", "at": 6.0, "bytes": 1920},
        {"type": "audio", "at": 6.04, "bytes": 1920},
        {"type": "transcript", "at": 7.5, "speaker": "assistant", "text": "Шестьдесят минут."},
        {"type": "call_ended", "at": 9.0, "compensations": {}, "turn_tape": [{"kind": "commit", "provisional": False}]},
    ]
    say = Mark(MarkKindEnum.SAY, "caller", 3.0, 5.2, 5.0)
    result = DepthResult(arm="control", events=base, probes=[(1, "q", True)], delivery=[(1, "q", 1, False)])
    clean = inspect_result(result, [say], 1, 0)
    assert clean["passed"], clean
    assert clean["details"]["turn_end_ms"] == [1000]
    overlay = Mark(MarkKindEnum.OVERLAY, "bystander", 10.0, 13.0, 12.5)
    bystander_events = [
        *base[:-1],
        {"type": "audio", "at": 11.0, "bytes": 1920},
        {"type": "transcript", "at": 12.0, "speaker": "assistant", "text": "Да, слушаю вас."},
        {
            "type": "call_ended",
            "at": 14.0,
            "compensations": {},
            "turn_tape": [{"kind": "commit", "provisional": False}] * 2,
        },
    ]
    replied = inspect_result(replace(result, events=bystander_events), [say, overlay], 1, 0)
    assert not replied["rows"]["no_bystander_replies"] and not replied["rows"]["commits_match_speech"], replied
    barged = inspect_result(
        replace(result, events=[*base[:3], {"type": "stop_playback", "at": 6.5}, *base[3:]]),
        [say],
        1,
        0,
    )
    assert not barged["rows"]["no_false_barges"] and barged["details"]["false_barges"] == 1, barged
    late = inspect_result(
        replace(result, events=[base[0], base[1], {"type": "audio", "at": 12.0, "bytes": 1920}, base[4], base[5]]),
        [say],
        1,
        0,
    )
    assert not late["rows"]["turn_ended"], late
    nudged = inspect_result(
        replace(
            result,
            events=[
                *base[:-1],
                {"type": "audio", "at": 11.0, "bytes": 1920},
                {"type": "transcript", "at": 12.0, "speaker": "assistant", "text": IDLE_REENGAGE_LINE},
                base[-1],
            ],
        ),
        [say, overlay],
        1,
        0,
    )
    assert nudged["rows"]["no_bystander_replies"], nudged


def configuration(auth: dict, base_url: str) -> dict:
    with httpx2.Client(base_url=base_url, headers=auth, timeout=15) as client:
        response = client.get(f"/api/assistants/{DEMO_ASSISTANT}")
        response.raise_for_status()
        config = response.json()
    for key in VOLATILE_CONFIG_KEYS:
        config.pop(key, None)
    return config


def prepared_overlay(
    step: Overlay | LineOverlay,
    condition: Condition,
    sources: Sources,
) -> tuple[np.ndarray, str, float]:
    if isinstance(step, Overlay):
        utterance = sources.readers[step.reader, step.index]
        label = f"{step.reader}-{step.index}"
    else:
        utterance = sources.lines[step.text]
        label = f"line:{step.text[:24]}"
    level_db = 0.0 if condition.bystander_db is None else condition.bystander_db
    samples = prepare_utterance(
        trimmed(utterance.samples, step.max_seconds),
        sources.caller_rms,
        level_db,
        condition.codec,
    )
    return samples, label, speech_end_seconds(samples)


def prepared_say(step: Say, condition: Condition, sources: Sources) -> tuple[np.ndarray, float]:
    samples = through_codec(sources.clips[step.turn.text].samples, condition.codec)
    return samples, speech_end_seconds(samples)


async def run_attempt(
    token: str,
    attempt: Attempt,
    sources: Sources,
    base_url: str,
    audio_dir: Path,
) -> tuple[DepthResult, list[Mark], int]:
    case = CASES[attempt.case]
    condition = CONDITIONS[attempt.condition]
    says = [step for step in case.steps if isinstance(step, Say)]
    transcript: list[dict] = []
    clock = ReplyClock(transcript)
    result = DepthResult(arm=attempt.condition)
    run = BridgeRun()
    line = NoisyLine(None, bed_for(attempt, sources))
    pending_probes = []
    try:
        async with recorded_web_call(token, DEMO_ASSISTANT, run, PLAYBACK_WAIT_CAP_S, base_url) as call:
            line.call = call
            call.hooks.append(clock.observe)
            await call.wait_greeting(GREETING_TIMEOUT)
            greeted = await call.wait_until(
                lambda c: turn_settled(c.events, time.monotonic()) and c.playback_drained(time.monotonic()),
                GREETING_TIMEOUT,
            )
            if not greeted and not call.ended:
                result.error = "greeting playback did not settle within QA budget"
            await line.start()
            try:
                index = 0
                depth = 0
                while index < len(case.steps) and result.error is None and not call.ended and not line.closed.is_set():
                    step = case.steps[index]
                    index += 1
                    if isinstance(step, Quiet):
                        await line.quiet(step.seconds)
                    elif isinstance(step, Overlay | LineOverlay):
                        samples, label, speech_end = prepared_overlay(step, condition, sources)
                        line.overlay(samples, label, speech_end)
                    else:
                        depth += 1
                        transcript.append({"type": "caller_turn", "role": "user", "text": step.turn.text})
                        before = len(transcript)
                        clock.begin_turn(before, len(call.events))
                        samples, speech_end = prepared_say(step, condition, sources)
                        mark = await line.say(samples, f"say-{depth}", speech_end)
                        if mark.end is None:
                            result.error = call.error or "the call ended while the caller was speaking"
                            break
                        followers = []
                        while (
                            index < len(case.steps)
                            and isinstance(case.steps[index], Overlay | LineOverlay)
                            and case.steps[index].trigger is OverlayTriggerEnum.REPLY_STARTED
                        ):
                            followers.append(case.steps[index])
                            index += 1
                        if followers and await call.wait_until(lambda c: clock.reply_started(), RESPONSE_TIMEOUT):
                            for follower in followers:
                                await asyncio.sleep(follower.delay_s)
                                overlay, label, overlay_end = prepared_overlay(follower, condition, sources)
                                line.overlay(overlay, label, overlay_end)
                        replied = await call.wait_until(lambda c: clock.replied(), RESPONSE_TIMEOUT)
                        settled = await call.wait_until(
                            lambda c: (
                                clock.settled(c.events, time.monotonic()) and c.playback_drained(time.monotonic())
                            ),
                            PLAYBACK_WAIT_CAP_S,
                        )
                        pending_probes.append(
                            (
                                depth,
                                step.turn,
                                before,
                                len(transcript),
                                replace(clock),
                                mark.speech_end,
                            )
                        )
                        if not replied or not settled:
                            result.error = (
                                f"turn {depth}: {'playback did not settle' if replied else 'no reply'} within QA budget"
                            )
                await line.quiet(END_SETTLE_S)
            finally:
                await line.stop()
            await call.end()
        result.compensations = (call.ended_frame or {}).get("compensations")
        result.events = call.events
        result.error = call.error or result.error
        result.dialogue = "\n".join(f"{m['role']}: {m['text']}" for m in transcript)
        result.audio_bytes = call.audio_bytes
        for depth, turn, before, stop, turn_clock, speech_end in pending_probes:
            await score_probe(result, depth, turn, transcript[:stop], before, turn_clock, speech_end)
    finally:
        save_bridge_run(
            run,
            audio_dir,
            {"attempt": asdict(attempt), "marks": [asdict(m) for m in line.marks], "says": len(says)},
        )
    return result, line.marks, line.clipped_samples


def progress_line(row: dict) -> dict:
    line = {key: row[key] for key in ("id", "status", "error") if key in row}
    if row["status"] == "completed":
        line["rows"] = row["checks"]["rows"]
        line["details"] = {k: v for k, v in row["checks"]["details"].items() if k != "compensations"}
        if row["result"]["error"]:
            line["error"] = row["result"]["error"]
    return line


def summarize(runs: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {}
    for run in runs:
        groups.setdefault(f"{run['case']}/{run['condition']}", []).append(run)
    summary = {}
    for key, rows in sorted(groups.items()):
        completed = [row for row in rows if row["status"] == "completed"]
        row_names = sorted({name for row in completed for name in row["checks"]["rows"]})
        ends = [ms for row in completed for ms in row["checks"]["details"]["turn_end_ms"] if ms >= 0]
        summary[key] = {
            "attempts": len(rows),
            "completed": len(completed),
            "passed": sum(1 for row in completed if row["checks"]["passed"]),
            "rows": {name: sum(1 for row in completed if row["checks"]["rows"][name]) for name in row_names},
            "turn_end_ms_p50": statistics.median(ends) if ends else None,
            "false_barges": sum(row["checks"]["details"]["false_barges"] for row in completed),
            "bystander_replies": sum(row["checks"]["details"]["bystander_replies"] for row in completed),
            "commits": sum(row["checks"]["details"]["commits"] for row in completed),
            "asides": sum(row["checks"]["details"]["asides"] for row in completed),
            "aside_check_ins": sum(row["checks"]["details"].get("aside_check_ins", 0) for row in completed),
            "resumed": sum(row["checks"]["details"].get("resumed", 0) for row in completed),
            "wordless": sum(row["checks"]["details"].get("wordless", 0) for row in completed),
            "clipped_samples": sum(row["checks"]["details"]["clipped_samples"] for row in completed),
            "errors": [row["result"]["error"] for row in completed if row["result"]["error"]],
        }
    return summary


def print_summary(summary: dict) -> None:
    for key, row in summary.items():
        print(
            f"{key:<32} passed {row['passed']}/{row['completed']} of {row['attempts']}  "
            f"turn_end p50 {row['turn_end_ms_p50']} ms  false_barges {row['false_barges']}  "
            f"bystander_replies {row['bystander_replies']}  commits {row['commits']}  asides {row['asides']}  "
            f"check_ins {row['aside_check_ins']}  resumed {row['resumed']}  wordless {row['wordless']}"
        )
        failing = {name: count for name, count in row["rows"].items() if count < row["completed"]}
        if failing:
            print(f"{'':<32} rows below full: {failing}")
        for error in row["errors"]:
            print(f"{'':<32} call error: {error}")


async def run_bank(args: argparse.Namespace) -> int:
    controls()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    cases = args.cases.split(",") if args.cases else list(CASES)
    conditions = args.conditions.split(",") if args.conditions else None
    attempts = plan_attempts(cases, conditions, args.repeats)
    sources = load_sources(
        {name: CASES[name] for name in cases},
        Path(args.demand_dir),
        Path(args.reader_dir),
        Path(args.clip_dir),
        Path(args.bystander_dir),
    )
    if args.restart and not restart_backend(Arm("noise-bank", {}, args.source), out):
        print("the dev backend did not come back after recreation", flush=True)
        return 2
    auth = get_auth_headers(args.base_url, DEFAULT_EMAIL, DEFAULT_PASSWORD)
    tree = args.source or BACKEND_DIR
    frozen = source_hash(tree)
    manifest = {
        "source_sha256": frozen,
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "assistant": configuration(auth, args.base_url),
        "data": data_manifest(sources, Path(args.demand_dir)),
        "conditions": {name: asdict(CONDITIONS[name]) for name in CONDITIONS},
        "cases": {name: asdict(CASES[name]) for name in cases},
        "attempts": [asdict(attempt) for attempt in attempts],
    }
    manifest_path = out / "manifest.json"
    if manifest_path.exists():
        previous = json.loads(manifest_path.read_text())
        if previous["source_sha256"] != frozen or previous["data"] != json.loads(json.dumps(manifest["data"])):
            print("existing manifest was made on a different source or data; use a fresh --out", flush=True)
            return 2
    else:
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    (out / "runs").mkdir(exist_ok=True)
    for attempt in attempts:
        path = out / "runs" / f"{attempt.id}.json"
        if path.exists():
            continue
        token = get_auth_headers(args.base_url, DEFAULT_EMAIL, DEFAULT_PASSWORD)["Authorization"].removeprefix(
            "Bearer "
        )
        if source_hash(tree) != frozen:
            print("source changed; remaining attempts unstarted", flush=True)
            return 3
        print(f"== {attempt.id}", flush=True)
        try:
            result, marks, clipped = await run_attempt(
                token,
                attempt,
                sources,
                args.base_url,
                out / "audio" / attempt.id,
            )
            says = sum(1 for step in CASES[attempt.case].steps if isinstance(step, Say))
            checks = inspect_result(result, marks, says, clipped)
            row = {
                **asdict(attempt),
                "status": "completed",
                "result": asdict(result),
                "marks": [asdict(m) for m in marks],
                "checks": checks,
            }
        except Exception as exc:
            row = {**asdict(attempt), "status": "error", "error": f"{type(exc).__name__}: {exc}"}
        path.write_text(json.dumps(row, ensure_ascii=False, indent=2))
        print(json.dumps(progress_line(row), ensure_ascii=False), flush=True)
        if row["status"] == "error":
            print("harness error; remaining attempts unstarted", flush=True)
            return 3
    runs = [json.loads(path.read_text()) for path in sorted((out / "runs").glob("*.json"))]
    summary = summarize(runs)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print_summary(summary)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Noise, bystander and false-barge bank on the demo assistant (paid web calls against the dev backend)"
    )
    parser.add_argument("--out", required=True)
    parser.add_argument("--base-url", default=API_BASE_URL)
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--cases", default="")
    parser.add_argument("--conditions", default="")
    parser.add_argument("--no-restart", dest="restart", action="store_false")
    parser.add_argument(
        "--source",
        type=backend_tree,
        default=None,
        help="run the backend tree at this path (mounted at /app) instead of the working tree",
    )
    parser.add_argument("--demand-dir", default=str(DEMAND_DIR))
    parser.add_argument("--reader-dir", default=str(READER_DIR))
    parser.add_argument("--clip-dir", default=str(CLIP_DIR))
    parser.add_argument("--bystander-dir", default=str(BYSTANDER_DIR))
    args = parser.parse_args()
    return asyncio.run(run_bank(args))


if __name__ == "__main__":
    sys.exit(main())
