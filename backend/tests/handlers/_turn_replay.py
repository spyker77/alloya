import asyncio
import base64
import heapq
import json
from collections import defaultdict, deque
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from src.ai.eou.detector import EndOfUtterance
from src.enums.assistant import FirstMessageModeEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import control_plane
from src.handlers.call_helpers.caller_vad import VadEvent
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.messages import caller_transcript_delta
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.state import CallState
from src.handlers.call_helpers.tool_dispatch import ToolDispatcher
from src.handlers.call_helpers.turn_tape import AUDIO_DELTA_EVENTS, TapeEventEnum
from src.handlers.web_call import WebCallHandler, WebCallState
from src.infrastructure.speechkit import BufferedSynthesisUsage, SpeechWord, StreamingSynthesisUsage, SynthesizedSpeech
from tests.handlers._factories import drain_handlers, make_call_handler, make_web_handler

FRAME_SECONDS = 0.02
TAIL_SECONDS = 3.0
SETTLE_YIELDS = 40
AUDIO_CHUNK_SECONDS = 0.1
UNRECORDED_LINE_MS_PER_CHAR = 70
VAD_CLOSE_AFTER_SILENCE_SECONDS = 0.04
OPENING_LINE = "Здравствуйте!"
INPUT_KINDS = frozenset(
    {
        TapeEventEnum.VAD.value,
        TapeEventEnum.PROVIDER.value,
        TapeEventEnum.PLAYOUT.value,
        TapeEventEnum.PLAYED.value,
    }
)
DECISION_KINDS = (
    TapeEventEnum.SPEECH.value,
    TapeEventEnum.COMMIT.value,
    TapeEventEnum.CONFIRM.value,
    TapeEventEnum.REQUEST.value,
    TapeEventEnum.TRANSCRIPT.value,
    TapeEventEnum.REJECT.value,
)
DECISION_FIELDS = ("kind", "caller_turn", "reason", "provisional", "source", "raw", "delta", "ambiguous")


async def settle() -> None:
    for _ in range(SETTLE_YIELDS):
        await asyncio.sleep(0)


class ReplayClock(ConversationClock):
    def __init__(self, start: float) -> None:
        self.time = start
        self.timers: list[tuple[float, int, asyncio.Future]] = []
        self.sequence = 0
        super().__init__()

    def now(self) -> float:
        return self.time

    async def wait(self, seconds: float) -> None:
        future = asyncio.get_running_loop().create_future()
        heapq.heappush(self.timers, (self.time + max(0.0, seconds), self.sequence, future))
        self.sequence += 1
        await future

    async def advance_to(self, deadline: float) -> None:
        while self.timers and self.timers[0][0] <= deadline:
            due, _, future = heapq.heappop(self.timers)
            self.time = max(self.time, due)
            if not future.done():
                future.set_result(None)
            await settle()
        self.time = max(self.time, deadline)
        await settle()


class ReplaySocket:
    recognized = None

    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.reply = None
        self.appended = 0
        self.state = SimpleNamespace(name="OPEN")

    async def send(self, message: dict) -> None:
        self.sent.append(provider_event(message))

    async def append(self, pcm: bytes) -> None:
        self.appended += 1

    async def close(self) -> None:
        self.state.name = "CLOSED"

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


@dataclass
class RecordedScores:
    clock: ReplayClock
    entries: deque[dict]
    unmatched: list[float] = field(default_factory=list)

    def score(self, frames: tuple[bytes, ...], rate: int, threshold: float) -> EndOfUtterance:
        raise AssertionError("a replayed endpoint score must come from the tape")

    async def scored(self, threshold: float) -> EndOfUtterance:
        if not self.entries:
            self.unmatched.append(self.clock.now())
            return EndOfUtterance(False, 0.0)
        entry = self.entries.popleft()
        if entry["threshold"] != threshold:
            self.unmatched.append(self.clock.now())
        await self.clock.wait(entry["at_ms"] / 1000 - self.clock.now())
        return EndOfUtterance(entry["complete"], entry["probability"])


@dataclass
class RecordedLines:
    lines: dict[str, deque[dict]]
    unrecorded: list[str] = field(default_factory=list)

    async def synthesize(
        self, text: str, voice: str, amplua: str, sample_rate: int, timeout: float, usage: BufferedSynthesisUsage
    ):
        recorded = self.lines.get(text)
        if recorded:
            entry = recorded[0] if len(recorded) == 1 else recorded.popleft()
            duration_ms = entry["duration_ms"]
            words = tuple(SpeechWord(word, start, end) for word, start, end in entry["words"])
        else:
            self.unrecorded.append(text)
            duration_ms = len(text) * UNRECORDED_LINE_MS_PER_CHAR
            words = ()
        speech = SynthesizedSpeech(b"\x00\x00" * (sample_rate * duration_ms // 1000), words)
        usage.attempts.append(StreamingSynthesisUsage(len(text), len(speech.data), bool(speech.data)))
        return speech


@dataclass
class TapeReplay:
    handler: CallWebSocketHandler | WebCallHandler
    socket: ReplaySocket
    scores: RecordedScores
    lines: RecordedLines

    def decisions(self) -> list[dict]:
        return decisions(self.handler.tape.to_list())

    def said(self, speaker: SpeakerEnum) -> list[str]:
        persisted = [call.args[0] for call in self.handler.update_call_messages.await_args_list]
        return [m.content for m in [*self.handler.state.messages, *persisted] if m.speaker is speaker]


def decisions(tape: list[dict]) -> list[dict]:
    return [
        {key: entry[key] for key in DECISION_FIELDS if key in entry}
        for entry in tape
        if entry["kind"] in DECISION_KINDS
    ]


def load_tape(path: Path) -> list[dict]:
    return json.loads(path.read_text())["turn_tape"]


def native_baseline_tape(tape: list[dict]) -> list[dict]:
    normalized = deepcopy(tape)
    previous = ""
    sources = {}
    snapshots = {}
    for entry in normalized:
        event = entry.get("event")
        if not isinstance(event, dict) or event.get("type") != "conversation.item.input_audio_transcription.completed":
            continue
        source = (event["item_id"], event.get("content_index", 0))
        consumed = sources.setdefault(source, previous)
        delta = caller_transcript_delta(consumed, event["transcript"])
        if delta.ambiguous:
            raise ValueError(f"Ambiguous baseline transcript: {source}")
        entry["baseline_event"] = deepcopy(event)
        snapshots[(entry["at_ms"], source)] = delta.text
        if delta.text:
            previous = event["transcript"]
            event["transcript"] = delta.text
        else:
            entry["kind"] = "baseline_snapshot"
    for entry in normalized:
        if entry["kind"] != TapeEventEnum.TRANSCRIPT.value:
            continue
        source = tuple(entry["source"])
        native = snapshots[(entry["at_ms"], source)]
        if native != entry["delta"]:
            raise ValueError(f"Baseline delta differs from captured decision: {source}")
        entry["baseline_raw"] = entry["raw"]
        entry["raw"] = native
    return normalized


def provider_events(entry: dict) -> list[tuple[float, dict]]:
    event = dict(entry["event"])
    at = entry["at_ms"] / 1000
    if event.get("type") == "response.created":
        response = dict(event["response"])
        if "origin" not in response:
            response["origin"] = {"generation": entry.get("generation", 0), "caller_turn": entry["caller_turn"]}
        event["response"] = response
    if event.get("type") not in AUDIO_DELTA_EVENTS:
        return [(at, event)]
    size = event.pop("bytes")
    until = entry.get("until_ms", entry["at_ms"]) / 1000
    chunks = max(1, round((until - at) / AUDIO_CHUNK_SECONDS))
    events = []
    for index in range(chunks):
        share = size // chunks + (1 if index < size % chunks else 0)
        share -= share % 2
        events.append(
            (
                at + (until - at) * index / chunks,
                {**event, "delta": base64.b64encode(b"\x00" * share).decode()},
            )
        )
    return events


def opening_line(ordered: list[dict]) -> str | None:
    first = next(
        (entry for entry in ordered if entry["kind"] in (TapeEventEnum.REQUEST.value, TapeEventEnum.SPEECH.value)),
        None,
    )
    if first is None or first["kind"] != TapeEventEnum.REQUEST.value:
        return None
    for entry in ordered:
        event = entry.get("event") or {}
        if entry["kind"] != TapeEventEnum.PROVIDER.value or event.get("type") != "response.done":
            continue
        for item in (event.get("response") or {}).get("output") or []:
            for part in item.get("content") or []:
                if part.get("transcript"):
                    return part["transcript"]
    return OPENING_LINE


def _handler(
    leg: str,
    clock: ReplayClock,
    socket: ReplaySocket,
    opening: str | None,
) -> CallWebSocketHandler | WebCallHandler:
    if leg == "web":
        handler = make_web_handler(
            session_id="replay-web",
            state=WebCallState(session_id="replay-web"),
            clock=clock,
        )
    else:
        handler = make_call_handler(call_id="replay-telephony", state=CallState(), clock=clock)
        handler.state.latest_media_timestamp = 1000
        handler.recorder = None
        handler.finalize_call_once = AsyncMock()
    if opening is not None:
        handler.assistant_config = handler.assistant_config.model_copy(
            update={"first_message_mode": FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST, "first_message": opening}
        )
    handler.realtime = CascadeProvider()
    handler.provider_ws = socket
    handler._control_task = None
    handler._routed_this_utterance = False
    handler.update_call_messages = AsyncMock(return_value=True)
    handler._launch_control_decision = Mock()
    handler._cp_launch_kb_prefetch = Mock()
    handler._cp_commit_assistant_turn = AsyncMock()
    handler._cp_persist_audio_history = AsyncMock()
    handler._cp_record_response_usage = AsyncMock()
    return handler


async def replay_tape(tape: list[dict], leg: str) -> TapeReplay:
    ordered = sorted(tape, key=lambda entry: entry["at_ms"])
    start = ordered[0]["at_ms"] / 1000 - FRAME_SECONDS
    end = ordered[-1]["at_ms"] / 1000 + TAIL_SECONDS
    clock = ReplayClock(start)
    socket = ReplaySocket()
    eou = sorted(
        (entry for entry in tape if entry["kind"] == TapeEventEnum.EOU.value),
        key=lambda entry: (entry["at_ms"] - entry["scoring_ms"], entry.get("score_id", 0)),
    )
    scores = RecordedScores(clock, deque(eou))
    recorded_lines: dict[str, deque[dict]] = defaultdict(deque)
    for entry in tape:
        if entry["kind"] == TapeEventEnum.LINE.value:
            recorded_lines[entry["text"]].append(entry)
    lines = RecordedLines(recorded_lines)
    inputs: list[tuple[float, int, str, object]] = []
    for index, entry in enumerate(ordered):
        if entry["kind"] not in INPUT_KINDS:
            continue
        if entry["kind"] == TapeEventEnum.PROVIDER.value:
            inputs.extend((at, index, TapeEventEnum.PROVIDER.value, event) for at, event in provider_events(entry))
        else:
            inputs.append((entry["at_ms"] / 1000, index, entry["kind"], entry))
    inputs.sort(key=lambda item: (item[0], item[1]))
    handler = _handler(leg, clock, socket, opening_line(ordered))
    rate = handler._cp_audio_rate
    real_to_thread = asyncio.to_thread
    recorded_score = scores.score

    async def to_thread(function, /, *args, **kwargs):
        if function is recorded_score:
            return await scores.scored(args[2])
        return await real_to_thread(function, *args, **kwargs)

    frame = b"\x00\x00" * int(rate * FRAME_SECONDS)
    with ExitStack() as stack:
        stack.enter_context(patch.object(control_plane, "score_caller_window", recorded_score))
        stack.enter_context(patch.object(control_plane, "synthesize_timed_line", lines.synthesize))
        stack.enter_context(patch.object(handler.realtime, "open_session", AsyncMock(return_value=socket)))
        stack.enter_context(patch.object(control_plane.CostService, "record_cost", AsyncMock()))
        stack.enter_context(patch.object(control_plane.CostService, "record_estimate", AsyncMock()))
        stack.enter_context(patch.object(ToolDispatcher, "build_tools", AsyncMock(return_value=[])))
        stack.enter_context(patch.object(asyncio, "to_thread", to_thread))
        opening = asyncio.create_task(handler._cp_open_session(socket))
        monitor = asyncio.create_task(handler._cp_silence_monitor_loop())
        next_frame = start + FRAME_SECONDS
        position = 0
        while next_frame <= end or position < len(inputs):
            if position == len(inputs) or next_frame <= inputs[position][0]:
                await clock.advance_to(next_frame)
                await handler._cp_caller_turns_frame(frame, rate)
                next_frame += FRAME_SECONDS
                continue
            at, _, kind, payload = inputs[position]
            position += 1
            await clock.advance_to(at)
            match kind:
                case TapeEventEnum.PROVIDER:
                    await handler._cp_dispatch_provider_event(payload)
                case TapeEventEnum.VAD:
                    await handler._cp_caller_vad_event(VadEvent(payload["event"]))
                case TapeEventEnum.PLAYOUT:
                    await handler._cp_own_playout(payload["active"])
                case TapeEventEnum.PLAYED:
                    handler._cp_on_playback_position(
                        payload["item_id"], payload["played_ms"], payload.get("stopped") is True
                    )
            await settle()
        for task in (opening, monitor):
            task.cancel()
        await asyncio.gather(opening, monitor, return_exceptions=True)
        await drain_handlers([handler])
    return TapeReplay(handler, socket, scores, lines)


async def hear(handler, seconds: float) -> None:
    rate = handler._cp_audio_rate
    frame = b"\x00\x00" * int(rate * FRAME_SECONDS)
    for _ in range(round(seconds / FRAME_SECONDS)):
        handler.clock.advance(FRAME_SECONDS)
        await handler._cp_caller_turns_frame(frame, rate)


async def spoken_turn(handler, speech_seconds: float, probability: float) -> None:
    def score(frames: tuple[bytes, ...], rate: int, threshold: float) -> EndOfUtterance:
        return EndOfUtterance(probability >= threshold, probability)

    with patch.object(control_plane, "score_caller_window", score):
        await handler._cp_caller_vad_event(VadEvent.SPEECH_STARTED)
        await hear(handler, speech_seconds)
        before = set(handler._caller_side_tasks or ())
        await handler._cp_caller_vad_event(VadEvent.SILENCE_STARTED)
        await asyncio.gather(*(set(handler._caller_side_tasks or ()) - before))
        await hear(handler, VAD_CLOSE_AFTER_SILENCE_SECONDS)
        await handler._cp_caller_vad_event(VadEvent.SPEECH_ENDED)
    await settle()
