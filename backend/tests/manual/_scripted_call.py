import asyncio
import re
import time
from dataclasses import dataclass, field, replace

from src.handlers.call_helpers.lines import CALLER_REPEAT_LINE, IDLE_FAREWELL_LINE, IDLE_REENGAGE_LINE

from ._conversation_runner import BRIDGE_LINES, turn_settled
from ._judge import judge_rubric
from ._spoken import normalize_spoken, spoken_values
from ._web_call import (
    GREETING_TIMEOUT,
    RESPONSE_TIMEOUT,
    VAD_CLOSE_SILENCE_S,
    caller_clip,
    fold_transcript_events,
    trailing_silence_seconds,
    web_call,
)

BARGE_IN_AFTER_S = 1.2
REPLY_GAP_S = 0.4
PLAYBACK_WAIT_CAP_S = 120.0
NON_ANSWER_LINES = BRIDGE_LINES | {IDLE_REENGAGE_LINE, IDLE_FAREWELL_LINE, CALLER_REPEAT_LINE}


@dataclass(frozen=True)
class Turn:
    kind: str
    text: str
    accept: tuple[int, ...] = ()
    require_stems: tuple[tuple[str, ...], ...] = ()
    forbid_stems: tuple[str, ...] = ()
    forbid_values: tuple[int, ...] = ()
    goal: str = ""
    grounded_rubric: str = ""


@dataclass
class DepthResult:
    arm: str
    probes: list[tuple[int, str, bool]] = field(default_factory=list)
    components: list[tuple[str, bool, bool]] = field(default_factory=list)
    hallucinations: list[tuple[int, str, list[str]]] = field(default_factory=list)
    latencies: list[tuple[int, bool, int]] = field(default_factory=list)
    substantive_latencies: list[tuple[int, bool, int]] = field(default_factory=list)
    delivery: list[tuple[int, str, int, bool]] = field(default_factory=list)
    answers: list[tuple[int, str]] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    error: str | None = None
    compensations: dict | None = None
    has_store: bool = False
    dialogue: str = ""
    audio_bytes: int = 0


@dataclass
class ReplyClock:
    transcript: list[dict]
    before: int = 0
    events_before: int = 0
    last_audio: float = 0.0
    reply_start: float | None = None
    answer_start: float | None = None
    saw_bridge: bool = False
    awaiting_answer_audio: bool = False

    def begin_turn(self, before: int, events_before: int) -> None:
        self.before = before
        self.events_before = events_before
        self.reply_start = None
        self.answer_start = None
        self.saw_bridge = False
        self.awaiting_answer_audio = False

    def reply_started(self) -> bool:
        return self.reply_start is not None

    def replied(self) -> bool:
        return len(self.transcript) > self.before

    def settled(self, events: list[dict], now: float) -> bool:
        replied = bool(substantive_replies(self.transcript, self.before)) or any(
            message["role"] == "assistant"
            and message["text"].strip() == CALLER_REPEAT_LINE
            and not message.get("interrupted")
            for message in self.transcript[self.before :]
        )
        return replied and turn_settled(events[self.events_before :], now)

    def observe(self, frame: dict, event: dict) -> None:
        match frame.get("type"):
            case "stop_playback" | "user_speaking" if frame.get("type") == "stop_playback" or frame.get("speaking"):
                self.reply_start = self.answer_start = None
                self.saw_bridge = self.awaiting_answer_audio = False
                self.last_audio = 0.0
            case "handoff":
                self.answer_start = None
                self.saw_bridge = self.awaiting_answer_audio = True
            case "audio":
                now = event["at"]
                if self.reply_start is None and now - self.last_audio > REPLY_GAP_S:
                    self.reply_start = now
                if self.awaiting_answer_audio:
                    self.answer_start = now
                    self.awaiting_answer_audio = False
                self.last_audio = now
            case "transcript" if frame.get("speaker") == "assistant":
                text = frame.get("text", "")
                previous_count = len(self.transcript)
                self.transcript[:] = fold_transcript_events([*self.transcript, {**frame, "role": "assistant"}])
                sequence = frame.get("sequence")
                if sequence is not None:
                    current = any(message.get("sequence") == sequence for message in self.transcript[self.before :])
                else:
                    current = len(self.transcript) != previous_count
                if not current or not text.strip():
                    return
                if text.strip() in NON_ANSWER_LINES:
                    self.saw_bridge = self.awaiting_answer_audio = True
                    self.answer_start = None
                elif self.answer_start is None and not self.saw_bridge:
                    self.answer_start = self.reply_start


def substantive_replies(transcript: list[dict], before: int) -> list[dict]:
    return [
        message
        for message in transcript[before:]
        if message["role"] == "assistant"
        and (message["text"].strip() or message.get("interrupted"))
        and message["text"].strip() not in NON_ANSWER_LINES
    ]


async def run_scripted_call(token: str, assistant_id: str, arm: str, script: list[Turn], barge_in: bool) -> DepthResult:
    transcript: list[dict] = []
    clock = ReplyClock(transcript)
    result = DepthResult(arm=arm)
    pending_probes = []

    async with web_call(token, assistant_id) as call:
        call.hooks.append(clock.observe)
        await call.wait_greeting(GREETING_TIMEOUT)
        greeted = await call.wait_until(
            lambda c: c.ended or (turn_settled(c.events, time.monotonic()) and c.playback_drained(time.monotonic())),
            GREETING_TIMEOUT,
        )
        if not greeted and not call.ended:
            result.error = "greeting playback did not settle within QA budget"
        for depth, turn in enumerate(script, start=1):
            if call.ended:
                result.error = f"call ended before planned turn {depth}"
                break
            if result.error:
                break
            transcript.append({"type": "caller_turn", "role": "user", "text": turn.text})
            before = len(transcript)
            clip = caller_clip(turn.text)
            clock.begin_turn(before, len(call.events))
            sent_at = await call.send_pcm(clip)
            speech_end = sent_at - trailing_silence_seconds(clip)
            await call.send_silence(VAD_CLOSE_SILENCE_S)
            if barge_in and turn.kind != "probe":
                await call.wait_until(lambda c: clock.reply_started(), RESPONSE_TIMEOUT)
                await asyncio.sleep(BARGE_IN_AFTER_S)
                continue
            replied = await call.wait_until(lambda c: clock.replied(), RESPONSE_TIMEOUT)
            settled = await call.wait_until(
                lambda c: clock.settled(c.events, time.monotonic()) and c.playback_drained(time.monotonic()),
                PLAYBACK_WAIT_CAP_S,
            )
            if turn.kind == "probe":
                pending_probes.append((depth, turn, before, len(transcript), replace(clock), speech_end))
            if not replied or not settled:
                result.error = f"turn {depth}: {'playback did not settle' if replied else 'no reply'} within QA budget"
                break
        await call.end()

    result.compensations = (call.ended_frame or {}).get("compensations")
    result.events = call.events
    result.error = call.error or result.error
    result.dialogue = "\n".join(f"{m['role']}: {m['text']}" for m in transcript)
    result.audio_bytes = call.audio_bytes
    for depth, turn, before, stop, turn_clock, speech_end in pending_probes:
        await score_probe(result, depth, turn, transcript[:stop], before, turn_clock, speech_end)
    return result


async def score_probe(
    result: DepthResult,
    depth: int,
    turn: Turn,
    transcript: list[dict],
    before: int,
    clock: ReplyClock,
    speech_end: float,
) -> None:
    replies = substantive_replies(transcript, before)
    result.delivery.append((depth, turn.text, len(replies), bool(replies) and bool(replies[-1].get("interrupted"))))
    said = " ".join(message["text"] for message in replies).lower()
    result.answers.append((depth, said))
    norm = normalize_spoken(said)
    value_ok = (not turn.accept) or bool(set(turn.accept) & spoken_values(said))
    if turn.goal:
        qualifier_ok = (await judge_rubric(turn.text, said, turn.goal)).passes
    else:
        qualifier_ok = all(any(stem in norm for stem in group) for group in turn.require_stems)
    started = clock.reply_start
    result.latencies.append(
        (
            depth,
            value_ok and qualifier_ok,
            round((started - speech_end) * 1000) if started is not None and started >= speech_end else -1,
        )
    )
    answer_started = clock.answer_start
    result.substantive_latencies.append(
        (
            depth,
            value_ok and qualifier_ok,
            round((answer_started - speech_end) * 1000)
            if answer_started is not None and answer_started >= speech_end
            else -1,
        )
    )
    invented = [stem for stem in turn.forbid_stems if re.search(stem, norm)]
    invented += [str(v) for v in set(turn.forbid_values) & spoken_values(said)]
    if turn.grounded_rubric and not (await judge_rubric(turn.text, said, turn.grounded_rubric)).passes:
        invented.append("contradicts-kb")
    if invented:
        result.hallucinations.append((depth, turn.text, invented))
    result.probes.append((depth, turn.text, value_ok and qualifier_ok))
    result.components.append((turn.text, value_ok, qualifier_ok))
    flag = "HALL" if invented else "HIT " if value_ok and qualifier_ok else "MISS"
    detail = "" if not turn.require_stems else f"  value={value_ok} qualifier={qualifier_ok}"
    print(f"    depth {depth:2d}: {flag}  {turn.text}{detail}", flush=True)
    if not (value_ok and qualifier_ok):
        print(f"              said: {said[:200]!r}", flush=True)
