import asyncio
import base64
import bisect
import contextvars
import copy
import logging
import random
import selectors
import struct
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import numpy as np
import orjson
import websockets
from fastapi.websockets import WebSocketDisconnect
from openai.types.chat import ChatCompletion
from pydantic_ai.usage import RunUsage

from src.ai.agents.kb_answer_agent import KbAnswerKindEnum, KbAnswerVerdict
from src.ai.eou.detector import EndOfUtterance
from src.config import CONFIG, Config
from src.enums.assistant import FirstMessageModeEnum, VoiceEngineEnum
from src.enums.telephony import SpeakerEnum
from src.handlers import call as call_module
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers import cascade, control_plane
from src.handlers.call_helpers.caller_vad import APM_CHUNK_MS, CallerVad, VadEvent
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.compensation import COMPENSATION_PREFIX, CompensationEnum
from src.handlers.call_helpers.constants import TIMEOUTS
from src.handlers.call_helpers.pcm_audio import lin2ulaw, ulaw2lin
from src.handlers.call_helpers.realtime_provider import CascadeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum
from src.handlers.call_helpers.response_output import ResponseOrigin
from src.handlers.call_helpers.state import ANSWER_SOURCES, CallState, HeardSourceEnum
from src.handlers.call_helpers.telephony.events import (
    TelephonyCallerVadEvent,
    TelephonyMarkReceived,
    TelephonyMediaReceived,
    TelephonyPlayoutEvent,
    TelephonyStreamStarted,
)
from src.handlers.call_helpers.telephony.livekit_bridge import PLAYOUT_TAIL_S, PLAYOUT_WATCH_S, WS_CLOSE_CALLER_LEFT
from src.handlers.call_helpers.tool_dispatch import ToolDispatcher, file_search_realtime
from src.handlers.call_helpers.turn_tape import AUDIO_DELTA_EVENTS, TEXT_DELTA_EVENTS, base64_size
from src.handlers.web_call import WebCallHandler, WebCallState
from src.infrastructure.speechkit import SPOKEN_LINES, SpeechWord, SynthesizedSpeech
from src.infrastructure.transcription import TranscriptUpdate
from src.services.cost_tracking import CostService
from src.services.knowledge_backends import KbAnswer, KbAnswerProgress, finished_kb_answer
from src.utils.time_utils import utcnow
from tests._transcript import clip_recognizer
from tests.e2e.fake_yandex import (
    FakeYandexRealtime,
    FaultEnum,
    NativeSearchEnum,
    NativeSearchPlan,
    SessionShape,
    WordlessEnum,
)
from tests.handlers._factories import make_call_handler, make_web_handler

LEGS = ("web", "telephony")
FRAME_SECONDS = 0.02
POLL_SECONDS = 0.02
DELIVERY_EPSILON = 1e-6
HORIZON_SECONDS = 900.0
SETTLE_SECONDS = 5.0
SPEECH_RMS = 6000.0
NOISE_POOL = 32
FRAME_ID_BYTES = 4
CARRIER_RATE = 8000
CARRIER_FRAME_BYTES = CARRIER_RATE * 20 // 1000
ULAW_ID_BASE = 127
ULAW_ID_DIGITS = 3
ULAW_SILENCE = 0xFF
ENGINE_CLOSE_CODE = 1000
LINEAR_TO_ULAW = dict(
    zip(struct.unpack(f"<{ULAW_ID_BASE}h", ulaw2lin(bytes(range(ULAW_ID_BASE)))), range(ULAW_ID_BASE), strict=True)
)
BROWSER_RATE = 24000
PROVIDER_RATE = 24000
LINE_MS_PER_CHAR = 70
DRAIN_GRACE_SECONDS = 0.15
DRAIN_FLOOR_SECONDS = 0.05
CONNECT_SECONDS = (0.05, 0.3)
COST_SECONDS = (0.001, 0.03)
LIVENESS_DEADLINE = TIMEOUTS.IDLE_REENGAGE_MIN_SILENCE + TIMEOUTS.PROVIDER_QUIET_DEADLINE
TRANSCRIPTION_COMPLETED = "conversation.item.input_audio_transcription.completed"
GREETING = "Здравствуйте! Чем могу помочь?"
MACHINERY_TOKENS = ('{"', "<tool_result", "[TOOL_CALL_START]", "```")
DUPLICATE_MIN_WORDS = 3
ANSWER_MIN_SECONDS = 0.2
NATIVE_CODE_START = 1000
NATIVE_CODE_STEP = 100
NATIVE_CODE_LIMIT = 32000
NATIVE_CODE_TOLERANCE = 2
NATIVE_WORD_COVERAGE = 0.9
CALLER_CHARS_PER_SECOND = (10.0, 18.0)
IN_FLIGHT_SECONDS = 0.05
CUT_TOLERANCE_SECONDS = 0.3
SIMULATED_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
PRODUCTION_REPLY_DELAY_MS = Config.model_fields["MANUAL_REPLY_DELAY_MS"].default
SPEAKER_LABELS = {SpeakerEnum.CALLER: "user", SpeakerEnum.ASSISTANT: "assistant"}
PHRASES = (
    "здравствуйте хочу записаться на стрижку",
    "а сколько это стоит",
    "у вас есть свободное время завтра",
    "мне удобно после шести вечера",
    "запишите меня пожалуйста на субботу",
    "а где вы находитесь",
    "подскажите режим работы салона",
    "можно оплатить картой на месте",
    "я хотел уточнить по поводу заказа",
    "перезвоните мне позже пожалуйста",
    "да всё верно",
    "нет спасибо не нужно",
    "а какие есть услуги для мужчин",
    "сколько по времени займёт процедура",
    "мастер анна сегодня работает",
    "хорошо тогда до встречи",
)
FAULT_CHOICES = (
    (FaultEnum.EMPTY_COMPLETION, (0.0, 0.1, 0.3)),
    (FaultEnum.CANCELLED, (0.0, 0.05, 0.15)),
    (FaultEnum.ACK_THEN_SILENT, (0.0, 0.03)),
    (FaultEnum.SILENT, (0.0, 0.03)),
    (FaultEnum.EMPTY_TEXT, (0.0, 0.03)),
    (FaultEnum.WS_DROP, (0.0, 0.02)),
    (FaultEnum.NARRATED_SEARCH, (0.0, 0.03)),
)
WORDLESS_CHOICES = (WordlessEnum.REISSUE, WordlessEnum.REISSUE, WordlessEnum.EMPTY, WordlessEnum.MISSING)
KNOWLEDGE_SHARE = 0.5
KNOWLEDGE_STORE = "vs_simulated"
KNOWLEDGE_SNIPPET = "Женская стрижка — 1500 рублей. Мужская стрижка — 1200 рублей."
KNOWLEDGE_SENTENCES = ("Женская стрижка стоит тысячу пятьсот рублей. ", "Мужская стоит тысячу двести.")
TWO_SENTENCE_SHARE = 0.5
NATIVE_SEARCH_SHARES = (0.5, 0.8, 1.0)
NATIVE_SEARCH_PAIRS = 542
NARRATED_FIRST_PASSES = 26
NARRATED_SHARE = NARRATED_FIRST_PASSES / NATIVE_SEARCH_PAIRS
SEARCH_SECONDS = ((1.3, 2.0), (2.0, 3.0), (3.0, 5.8))
SEARCH_WEIGHTS = (0.89, 0.1, 0.01)
NARRATION_MS = (1500, 3000)
SPEECH_CANCEL_SECONDS = (0.2, 0.6)
UNANSWERED_FAULTS = frozenset({FaultEnum.SILENT, FaultEnum.EMPTY_TEXT})
SPEAKING_CLIP: contextvars.ContextVar[str | None] = contextvars.ContextVar("speaking_clip", default=None)


OPEN_FINDINGS = {
    "double_answer": (
        "a reply requested for an early-committed fragment inherits the continuation's authority at response.created, "
        "and on the carrier a caller who talks over our playout in slow fragments has each fragment answered until "
        "the next one is confirmed; rebinding responses to requests awaits the founder (docs/quality.md)"
    ),
    "narration_unanswered_after_reconnect": (
        "a reconnect between Max's spoken lookup and the answer it creates by itself leaves the turn settled by the "
        "lookup, so nothing re-drives the question (docs/voice.md, reconnect history)"
    ),
}


class SimulationStalled(RuntimeError):
    pass


class SimulatedOutage(RuntimeError):
    pass


@dataclass(frozen=True)
class CallerTurn:
    words: tuple[str, ...]
    segments: tuple[float, ...]
    pauses: tuple[float, ...]
    lead: float
    barge_after: float | None


@dataclass(frozen=True)
class ProviderTiming:
    network: float
    transcription: tuple[float, float]
    slow_share: float
    slow_transcription: tuple[float, float]
    text: tuple[float, float]
    first_audio: tuple[float, float]
    stream_speed: float
    reply_ms: tuple[int, int]


@dataclass(frozen=True)
class KnowledgeTiming:
    native_search: float
    our_search: tuple[float, float]
    first_sentence: tuple[float, float]
    answer_rest: tuple[float, float]
    verdict: tuple[float, float]


@dataclass(frozen=True)
class Scenario:
    seed: int
    leg: str
    greeting: bool
    turns: tuple[CallerTurn, ...]
    patience: float
    hangup_lead: float
    client_network: float
    provider: ProviderTiming
    shape: SessionShape
    faults: tuple[tuple[FaultEnum, float], ...]
    eou_latency: tuple[float, float]
    eou_misfire: float
    tts_latency: tuple[float, float]
    tts_failure: float
    warm_lines: bool
    knowledge: KnowledgeTiming | None


@dataclass(frozen=True)
class Violation:
    kind: str
    at: float
    detail: str


@dataclass
class SimulationOutcome:
    engine: VoiceEngineEnum
    scenario: Scenario
    violations: list[Violation]
    virtual_seconds: float
    reply_gaps: list[float]
    compensations: Counter[str]
    faults: Counter[str]
    commands: Counter[str]
    knowledge: Counter[str]
    tape: list[dict]
    native: list[dict]


def draw(rng: random.Random, bounds: tuple[float, float]) -> float:
    return rng.uniform(bounds[0], bounds[1])


def caller_turn(rng: random.Random, phrase: str, chars_per_second: float) -> CallerTurn:
    words = tuple(phrase.split())
    pieces = min(len(words), 1 if rng.random() < 0.7 else rng.randint(2, 3))
    bounds = [round(index * len(words) / pieces) for index in range(pieces + 1)]
    return CallerTurn(
        words=words,
        segments=tuple(
            round(len(" ".join(words[bounds[index] : bounds[index + 1]])) / chars_per_second * rng.uniform(0.9, 1.1), 3)
            for index in range(pieces)
        ),
        pauses=tuple(round(rng.uniform(0.15, 1.4), 3) for _ in range(pieces - 1)),
        lead=round(rng.uniform(0.2, 2.5), 3),
        barge_after=round(rng.uniform(0.2, 1.5), 3) if rng.random() < 0.15 else None,
    )


def knowledge_timing(seed: int) -> KnowledgeTiming | None:
    rng = random.Random(f"knowledge:{seed}")
    if rng.random() >= KNOWLEDGE_SHARE:
        return None
    return KnowledgeTiming(
        native_search=rng.choice(NATIVE_SEARCH_SHARES),
        our_search=(0.3, round(rng.uniform(0.5, 1.2), 3)),
        first_sentence=(0.4, round(rng.uniform(0.8, 2.5), 3)),
        answer_rest=(0.0, 0.4),
        verdict=(0.2, 0.6),
    )


def make_scenario(seed: int, leg: str) -> Scenario:
    rng = random.Random(f"scenario:{seed}")
    rate = rng.uniform(CALLER_CHARS_PER_SECOND[0], CALLER_CHARS_PER_SECOND[1])
    return Scenario(
        seed=seed,
        leg=leg,
        greeting=rng.random() < 0.8,
        turns=tuple(caller_turn(rng, phrase, rate) for phrase in rng.sample(PHRASES, rng.randint(1, 5))),
        patience=round(LIVENESS_DEADLINE + rng.uniform(1.0, 5.0), 3),
        hangup_lead=round(rng.uniform(0.3, 3.0), 3),
        client_network=round(rng.uniform(0.005, 0.06), 4),
        provider=ProviderTiming(
            network=round(rng.uniform(0.005, 0.05), 4),
            transcription=(0.05, 0.15),
            slow_share=rng.choice((0.0, 0.05, 0.15)),
            slow_transcription=(0.15, rng.choice((0.3, 0.6, 1.2))),
            text=(0.05, 0.15),
            first_audio=(0.25, round(rng.uniform(0.5, 1.6), 3)),
            stream_speed=round(rng.uniform(4.0, 40.0), 2),
            reply_ms=(800, rng.choice((2500, 4000, 6000))),
        ),
        shape=SessionShape(wordless=rng.choice(WORDLESS_CHOICES).value),
        faults=tuple((fault, rng.choice(rates)) for fault, rates in FAULT_CHOICES),
        eou_latency=(0.02, round(rng.uniform(0.05, 0.2), 3)),
        eou_misfire=rng.choice((0.0, 0.05, 0.15)),
        tts_latency=(0.08, round(rng.uniform(0.2, 0.9), 3)),
        tts_failure=rng.choice((0.0, 0.0, 0.05)),
        warm_lines=rng.random() < 0.8,
        knowledge=knowledge_timing(seed),
    )


@asynccontextmanager
async def no_database():
    yield SimpleNamespace(commit=AsyncMock())


async def billed_now(db: object, call: object) -> datetime:
    return utcnow()


class LeasedSession:
    def __init__(self, db: object) -> None:
        self.heartbeat = AsyncMock(return_value=True)


class VirtualSelector(selectors.BaseSelector):
    def __init__(self) -> None:
        self.loop: SimulatedLoop | None = None
        self.keys: dict[int, selectors.SelectorKey] = {}

    def register(self, fileobj, events, data=None) -> selectors.SelectorKey:
        fd = fileobj if isinstance(fileobj, int) else fileobj.fileno()
        if self.keys:
            raise RuntimeError(f"a simulated call opened real I/O on fd {fd}")
        key = selectors.SelectorKey(fileobj, fd, events, data)
        self.keys[fd] = key
        return key

    def unregister(self, fileobj) -> selectors.SelectorKey:
        return self.keys.pop(fileobj if isinstance(fileobj, int) else fileobj.fileno())

    def select(self, timeout=None) -> list:
        if timeout is None:
            raise SimulationStalled("every task is waiting and no timer can wake one")
        if timeout > 0:
            self.loop.virtual_now += timeout
        return []

    def get_map(self) -> dict[int, selectors.SelectorKey]:
        return self.keys

    def close(self) -> None:
        self.keys.clear()


class SimulatedLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self.virtual_now = 0.0
        selector = VirtualSelector()
        super().__init__(selector)
        selector.loop = self

    def time(self) -> float:
        return self.virtual_now

    def run_in_executor(self, executor, func, *args):
        raise RuntimeError(f"a simulated call handed {func!r} to a thread")


class SimulatedClock(ConversationClock):
    def __init__(self, loop: SimulatedLoop) -> None:
        self.loop = loop
        super().__init__()

    def now(self) -> float:
        return self.loop.time()


class GroundTruthProbe:
    def __init__(self) -> None:
        self.vad = CallerVad()

    def observe(self, pcm: bytes, rate: int) -> list[VadEvent]:
        chunk = rate * 2 * APM_CHUNK_MS // 1000
        silence = bytes(chunk)
        return [
            event
            for start in range(0, len(pcm) - chunk + 1, chunk)
            if (event := self.vad.observe(pcm[start : start + chunk] != silence, APM_CHUNK_MS))
        ]

    def reset(self) -> None:
        self.vad.reset()


class LogCapture(logging.Handler):
    def __init__(self, world: "World") -> None:
        super().__init__(level=logging.WARNING)
        self.world = world

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith("src"):
            return
        message = record.getMessage()
        if message.startswith(COMPENSATION_PREFIX):
            kind = message.split()[1]
            self.world.compensations[kind] += 1
            if kind == CompensationEnum.KB_ANSWER_CUT:
                self.world.answer_cuts += 1
            if kind == CompensationEnum.SESSION_ABANDONED and not any(link.live for link in self.world.links):
                self.world.abandoned_between_sessions.append(self.world.now)
        if record.levelno < logging.ERROR:
            return
        error = record.exc_info[1] if record.exc_info else None
        if error is None:
            self.world.error_logs.append(message)
        elif not isinstance(error, SimulatedOutage):
            self.world.violation("crash", f"{record.name}: {message}: {error!r}")


class ProviderLink:
    def __init__(self, world: "World") -> None:
        self.world = world
        self.to_engine: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
        self.to_fake: asyncio.Queue[tuple[str, float] | None] = asyncio.Queue()
        self.buffered: set[int] = set()
        self.heard_words = 0
        self.last_down = world.now
        self.last_up = world.now
        self.streaming: set[str | None] = set()
        self.state = SimpleNamespace(name="OPEN")
        self.fake_closed = False
        self.opened_at = world.now
        self.adopted_at: float | None = None
        self.ended_at: float | None = None
        self.lost_requests = 0
        self.engine = EngineEnd(self)
        self.peer = FakeEnd(self)

    def up_time(self, kind: str) -> float:
        self.last_up = max(self.world.now + self.world.provider_delay(kind), self.last_up + DELIVERY_EPSILON)
        return self.last_up

    def end(self) -> None:
        if self.ended_at is None:
            self.ended_at = self.world.now

    @property
    def live(self) -> bool:
        return self.adopted_at is not None and self.ended_at is None

    def down_time(self, event: dict) -> float:
        timing = self.world.scenario.provider
        kind = str(event.get("type"))
        delay = self.world.provider_delay(kind)
        floor = self.last_down + DELIVERY_EPSILON
        if kind == TRANSCRIPTION_COMPLETED:
            rng = self.world.stream("transcription")
            slow = rng.random() < timing.slow_share
            delay += draw(rng, timing.slow_transcription if slow else timing.transcription)
        elif kind in TEXT_DELTA_EVENTS:
            delay += draw(self.world.stream("text"), timing.text)
        elif kind in AUDIO_DELTA_EVENTS:
            response = event.get("response_id")
            if response in self.streaming:
                seconds = base64_size(event.get("delta") or "") / (PROVIDER_RATE * 2)
                floor = max(floor, self.last_down + seconds / timing.stream_speed)
            else:
                self.streaming.add(response)
                delay += draw(self.world.stream("first-audio"), timing.first_audio)
        self.last_down = max(self.world.now + delay, floor)
        return self.last_down


class EngineEnd:
    def __init__(self, link: ProviderLink) -> None:
        self.link = link
        self.state = link.state

    async def send(self, message: str) -> None:
        link = self.link
        if self.state.name != "OPEN":
            raise websockets.ConnectionClosedOK(None, None)
        frame_id = 0
        if message.startswith('{"type":"input_audio_buffer.append"'):
            frame_id = link.world.forwarding
            kind = "input_audio_buffer.append"
        else:
            kind = str(orjson.loads(message).get("type"))
            link.world.commands.append((link.world.now, kind))
        if link.adopted_at is None:
            link.adopted_at = link.world.now
        link.world.loop.call_at(link.up_time(kind), link.to_fake.put_nowait, (message, frame_id))

    def __aiter__(self) -> "EngineEnd":
        return self

    async def __anext__(self) -> str:
        delivered = await self.link.to_engine.get()
        if delivered is None:
            self.state.name = "CLOSED"
            self.link.to_engine.put_nowait(None)
            raise StopAsyncIteration
        message, words = delivered
        if words:
            self.link.world.transcribed.append((self.link.world.now, words))
        return message

    async def close(self) -> None:
        if self.state.name == "CLOSED":
            return
        self.state.name = "CLOSED"
        link = self.link
        link.end()
        link.world.loop.call_at(link.up_time("close"), link.to_fake.put_nowait, None)
        link.to_engine.put_nowait(None)


class FakeEnd:
    def __init__(self, link: ProviderLink) -> None:
        self.link = link

    async def send(self, message: str) -> None:
        link = self.link
        if link.fake_closed or link.state.name != "OPEN":
            raise websockets.ConnectionClosedOK(None, None)
        event = orjson.loads(message)
        words = link.world.take_emitted() if event.get("type") == TRANSCRIPTION_COMPLETED else ""
        link.world.loop.call_at(link.down_time(event), link.to_engine.put_nowait, (message, words))

    def __aiter__(self) -> "FakeEnd":
        return self

    async def __anext__(self) -> str:
        delivered = await self.link.to_fake.get()
        if delivered is None:
            raise StopAsyncIteration
        message, frame_id = delivered
        if frame_id:
            self.link.buffered.add(frame_id)
            self.link.world.fake.heard_caller_speech()
        elif message.startswith('{"type":"input_audio_buffer.clear"'):
            self.link.buffered.clear()
        return message

    async def close(self) -> None:
        link = self.link
        if link.fake_closed:
            return
        link.fake_closed = True
        link.end()
        link.last_down = max(link.world.now + link.world.provider_delay("close"), link.last_down + DELIVERY_EPSILON)
        link.world.loop.call_at(link.last_down, link.to_engine.put_nowait, None)
        link.to_fake.put_nowait(None)


class SimulatedYandex(FakeYandexRealtime):
    def __init__(self, world: "World") -> None:
        self.world = world
        self.drawn: FaultEnum | None = None
        self.implicit_pending = False
        self.searching: str | None = None
        self.heard_while_searching: set[str] = set()
        super().__init__()
        self.configure(world.scenario.shape)

    async def _handler(self, ws) -> None:
        self._pending_items = []
        self._heard = ""
        self._last_transcript = ""
        self._buffer_ms = 0.0
        self._buffer = bytearray()
        self.manual_turns = False
        self.file_search = False
        self._streaming_rid = None
        self._cancelled_rid = None
        self.searching = None
        await super()._handler(ws)

    async def _transcribe_committed_turn(self, ws) -> None:
        self._buffer_ms = 0.0
        self._buffer.clear()
        self._item_seq += 1
        item = f"item_heard_{self._item_seq}"
        words = self.world.take_heard_words(ws.link)
        if words:
            self._script_idx += 1
        if self.transcribe_on_create:
            self._pending_items.append((item, words, bool(words)))
            return
        self.world.emitted = words
        await self._transcribe(ws, words, bool(words), item)

    def _commit_implicitly(self) -> None:
        super()._commit_implicitly()
        self.implicit_pending = True

    async def _transcribe_pending_items(self, ws) -> None:
        if self.implicit_pending:
            self.implicit_pending = False
            item = self._pending_items[-1][0]
            if words := self.world.take_heard_words(ws.link):
                self._pending_items[-1] = (item, words, True)
                self._script_idx += 1
        self.world.emitted = " ".join(words for _, words, _ in self._pending_items if words)
        await super()._transcribe_pending_items(ws)

    async def _respond(self, ws, answering_caller: bool) -> None:
        self.audio_ms = self.world.reply_ms()
        self.drawn = self.world.draw_fault()
        if self.drawn in UNANSWERED_FAULTS:
            ws.link.lost_requests += 1
        self.native_search = self.world.draw_native_search()
        if self.native_search is not None:
            self.search_ms = self.world.search_ms()
            self.narration_ms = self.world.narration_ms()
        await super()._respond(ws, answering_caller)

    async def _search_natively(self, ws, rid: str, item: str, plan: NativeSearchPlan) -> None:
        self.world.knowledge[f"first_pass_{plan.first_pass.value}"] += 1
        if plan.first_pass is NativeSearchEnum.NARRATED:
            self.world.narrations.add(item)
        await super()._search_natively(ws, rid, item, plan)

    async def _search_silently(self, ws, rid: str, search_ms: int) -> bool:
        self.searching = rid
        try:
            searched = await super()._search_silently(ws, rid, search_ms)
        finally:
            if self.searching == rid:
                self.searching = None
        if not searched:
            self.world.knowledge["search_cut"] += 1
        return searched

    async def _answer_unrequested(self, ws, rid: str, item: str, answer_ms: int) -> None:
        self.world.knowledge["second_pass"] += 1
        self.world.continuation_links[rid] = ws.link
        await super()._answer_unrequested(ws, rid, item, answer_ms)

    async def _speak(
        self,
        ws,
        rid: str,
        item: str,
        chunks: tuple[str, ...],
        audio_ms: int,
        answering_caller: bool,
    ) -> None:
        self.world.item_responses[item] = rid
        await super()._speak(ws, rid, item, chunks, audio_ms, answering_caller)

    def _drop_request(self, ws) -> None:
        super()._drop_request(ws)
        ws.link.lost_requests += 1
        self.world.knowledge["request_dropped"] += 1

    def _release_continuation(self, ws, rid: str) -> None:
        if self._cancelled_rid == rid or ws.link.ended_at is not None:
            super()._release_continuation(ws, rid)
            return
        self.world.loop.call_at(ws.link.last_down, super()._release_continuation, ws, rid)

    def heard_caller_speech(self) -> None:
        rid = self.searching
        if rid is None or rid in self.heard_while_searching:
            return
        self.heard_while_searching.add(rid)
        self.world.loop.call_later(
            draw(self.world.stream("speech-cancel"), SPEECH_CANCEL_SECONDS),
            self.cut_search,
            rid,
        )

    def cut_search(self, rid: str) -> None:
        if self.searching == rid:
            self._cancelled_rid = rid
            self.world.knowledge["search_cut_by_speech"] += 1

    def _take_fault(self, fault: FaultEnum) -> bool:
        if self.drawn is not fault:
            return False
        self.drawn = None
        self.world.faults[fault.value] += 1
        return True


class Browser:
    def __init__(self, world: "World") -> None:
        self.world = world
        noise = np.random.default_rng(world.scenario.seed)
        samples = int(BROWSER_RATE * FRAME_SECONDS)
        pool = noise.normal(0.0, SPEECH_RMS, (NOISE_POOL, samples)).clip(-32767, 32767).astype("<i2")
        self.speech_pool = [frame.tobytes()[FRAME_ID_BYTES:] for frame in pool]
        self.silence = self.frame_message(bytes(samples * 2))
        self.inbox: asyncio.Queue[str | None] = asyncio.Queue()
        self.last_up = 0.0
        self.last_down = 0.0
        self.next_start = 0.0
        self.item: str | None = None
        self.utterance_start = 0.0
        self.drain: asyncio.TimerHandle | None = None
        self.open = True

    @staticmethod
    def frame_message(pcm: bytes) -> str:
        return orjson.dumps({"type": "audio", "audio": base64.b64encode(pcm).decode()}).decode()

    def speech_frame(self) -> str:
        frame_id = self.world.register_speech_frame()
        pcm = frame_id.to_bytes(FRAME_ID_BYTES, "little") + self.speech_pool[frame_id % NOISE_POOL]
        return self.frame_message(pcm)

    @staticmethod
    def frame_id_of(pcm: bytes) -> int:
        return int.from_bytes(pcm[:FRAME_ID_BYTES], "little")

    async def receive_text(self) -> str:
        message = await self.inbox.get()
        if message is None:
            raise WebSocketDisconnect(ENGINE_CLOSE_CODE)
        return message

    async def send_json(self, data: dict) -> None:
        if not self.open:
            raise RuntimeError("the browser closed its socket")
        if data.get("type") == "transcript":
            self.world.sent_rows.append((self.world.now, data["sequence"], data["speaker"], data.get("text") or ""))
        kind = str(data.get("type"))
        self.last_down = max(self.world.now + self.world.client_delay(kind), self.last_down + DELIVERY_EPSILON)
        self.world.loop.call_at(self.last_down, self.receive, data, SPEAKING_CLIP.get())

    def send(self, message: str, kind: str) -> None:
        if not self.open:
            return
        self.last_up = max(self.world.now + self.world.client_delay(kind), self.last_up + DELIVERY_EPSILON)
        self.world.loop.call_at(self.last_up, self.inbox.put_nowait, message)

    def report(self, message: dict) -> None:
        self.send(orjson.dumps(message).decode(), str(message["type"]))

    def receive(self, data: dict, clip: str | None) -> None:
        if not self.open:
            return
        match data.get("type"):
            case "audio":
                self.play(data["audio"], data.get("item_id"), clip)
            case "stop_playback":
                self.stop()
            case "user_speaking":
                if data.get("speaking"):
                    self.stop()
            case "call_ended":
                self.world.frames.append(data)
                self.world.engine_ended_at = self.world.now
                remaining = max(0.0, self.next_start - self.world.now)
                if remaining > DRAIN_FLOOR_SECONDS:
                    self.world.loop.call_later(remaining + DRAIN_GRACE_SECONDS, self.disconnect)
                else:
                    self.disconnect()
            case _:
                self.world.frames.append(data)

    def play(self, audio: str, item: str | None, clip: str | None) -> None:
        now = self.world.now
        idle = self.next_start < now
        if idle:
            self.next_start = now
            self.world.audible_from = now
            self.world.spans.append([now, now])
        seconds = base64_size(audio) / (BROWSER_RATE * 2)
        self.world.heard(item or clip, now, seconds)
        if idle or (item is not None and item != self.item):
            self.item = item
            self.utterance_start = self.next_start
            self.report({"type": "playback", "active": True})
        self.next_start += seconds
        self.world.audible_until = self.next_start
        self.world.spans[-1][1] = self.next_start
        if self.drain is not None:
            self.drain.cancel()
        self.drain = self.world.loop.call_at(self.next_start, self.drained)

    def position(self) -> dict:
        if self.next_start == 0:
            return {"item_id": self.item, "played_ms": 0}
        playhead = min(self.world.now, self.next_start)
        return {"item_id": self.item, "played_ms": max(0, round((playhead - self.utterance_start) * 1000))}

    def drained(self) -> None:
        self.drain = None
        if not self.open:
            return
        position = self.position()
        if position["item_id"]:
            self.report({"type": "playback_position", **position})
        self.report({"type": "playback", "active": False})

    def stop(self) -> None:
        position = self.position()
        if self.drain is not None:
            self.drain.cancel()
            self.drain = None
            self.world.audible_until = self.world.now
            self.world.cut_span()
        self.next_start = 0.0
        self.item = None
        if position["item_id"]:
            self.report({"type": "playback_position", **position})
        self.report({"type": "playback", "active": False})

    def hang_up(self) -> None:
        self.disconnect()

    def disconnect(self) -> None:
        if not self.open:
            return
        self.report({"type": "end"})
        self.open = False
        if self.drain is not None:
            self.drain.cancel()
            self.drain = None
            self.world.audible_until = min(self.world.audible_until, self.world.now)
            self.world.cut_span()
        self.world.loop.call_at(self.last_up + DELIVERY_EPSILON, self.inbox.put_nowait, None)

    async def microphone(self) -> None:
        while self.open:
            self.send(self.speech_frame() if self.world.speaking else self.silence, "audio")
            await asyncio.sleep(FRAME_SECONDS)


async def knowledge_tools(dispatcher: ToolDispatcher) -> list[dict]:
    dispatcher.has_knowledge = True
    dispatcher.knowledge_checked = True
    dispatcher.vector_store_id = KNOWLEDGE_STORE
    return [file_search_realtime(KNOWLEDGE_STORE)]


class SimulatedKnowledge:
    def __init__(self, world: "World") -> None:
        self.world = world

    @property
    def timing(self) -> KnowledgeTiming:
        assert self.world.scenario.knowledge is not None
        return self.world.scenario.knowledge

    async def search(self, vector_store_id: str, query: str) -> str:
        await asyncio.sleep(draw(self.world.stream("our-search"), self.timing.our_search))
        return KNOWLEDGE_SNIPPET

    async def answer(
        self,
        vector_store_id: str,
        query: str,
        history: str,
        realtime_model: str,
        instructions: str,
        progress: KbAnswerProgress,
    ) -> KbAnswer:
        rng = self.world.stream("our-answer")
        sentences = KNOWLEDGE_SENTENCES if rng.random() < TWO_SENTENCE_SHARE else KNOWLEDGE_SENTENCES[:1]
        await asyncio.sleep(draw(rng, self.timing.first_sentence))
        progress.note_delta(sentences[0])
        for sentence in sentences[1:]:
            await asyncio.sleep(draw(rng, self.timing.answer_rest))
            progress.note_delta(sentence)
        self.world.knowledge["our_answer_written"] += 1
        return finished_kb_answer(progress.text, 1900, 20)

    async def check(self, prompt: str) -> SimpleNamespace:
        await asyncio.sleep(draw(self.world.stream("answer-check"), self.timing.verdict))
        return SimpleNamespace(output=KbAnswerVerdict(kind=KbAnswerKindEnum.INFORMATION), usage=RunUsage())


@dataclass(frozen=True)
class CarrierClosed:
    code: int


class Carrier:
    def __init__(self, world: "World") -> None:
        self.world = world
        noise = np.random.default_rng(world.scenario.seed)
        payload = CARRIER_FRAME_BYTES - ULAW_ID_DIGITS
        self.speech_pool = [bytes(noise.integers(0, ULAW_SILENCE, payload, dtype=np.uint8)) for _ in range(NOISE_POOL)]
        self.silence = base64.b64encode(bytes([ULAW_SILENCE]) * CARRIER_FRAME_BYTES).decode()
        self.inbox: asyncio.Queue[object] = asyncio.Queue()
        self.last_up = 0.0
        self.last_down = 0.0
        self.open = True
        self.vad = CallerVad()
        self.queued_until = 0.0
        self.active = False
        self.marks: list[str] = []
        self.watch: asyncio.TimerHandle | None = None
        self.drain: asyncio.TimerHandle | None = None
        self.idle: asyncio.TimerHandle | None = None

    def speech_payload(self) -> str:
        frame_id = self.world.register_speech_frame()
        digits = bytes((frame_id // ULAW_ID_BASE**power) % ULAW_ID_BASE for power in range(ULAW_ID_DIGITS))
        return base64.b64encode(digits + self.speech_pool[frame_id % NOISE_POOL]).decode()

    @staticmethod
    def frame_id_of(pcm: bytes) -> int:
        samples = struct.unpack(f"<{ULAW_ID_DIGITS}h", pcm[: ULAW_ID_DIGITS * 2])
        if any(sample not in LINEAR_TO_ULAW for sample in samples):
            return 0
        return sum(LINEAR_TO_ULAW[sample] * ULAW_ID_BASE**power for power, sample in enumerate(samples))

    def up(self, event: object) -> None:
        if not self.open:
            return
        kind = type(event).__name__
        self.last_up = max(self.world.now + self.world.client_delay(kind), self.last_up + DELIVERY_EPSILON)
        self.world.loop.call_at(self.last_up, self.inbox.put_nowait, event)

    def down(self, action: Callable[[], None], kind: str) -> None:
        self.last_down = max(self.world.now + self.world.client_delay(kind), self.last_down + DELIVERY_EPSILON)
        self.world.loop.call_at(self.last_down, action)

    async def receive_text(self) -> object:
        event = await self.inbox.get()
        if isinstance(event, CarrierClosed):
            raise WebSocketDisconnect(event.code)
        return event

    async def close(self) -> None:
        if not self.open:
            return
        self.open = False
        if self.world.hung_up_at is None:
            self.world.engine_ended_at = self.world.now
            self.world.unplayed_at_close = max(0.0, self.queued_until - self.world.now)
        self.stop_playout()
        self.inbox.put_nowait(CarrierClosed(ENGINE_CLOSE_CODE))

    def hang_up(self) -> None:
        self.up(CarrierClosed(WS_CLOSE_CALLER_LEFT))
        self.open = False
        self.stop_playout()

    async def send_audio(self, websocket: object, payload: str) -> bool:
        if not self.open:
            return False
        self.down(
            partial(self.play, base64_size(payload) / CARRIER_RATE, self.world.sending_item, SPEAKING_CLIP.get()),
            "media",
        )
        return True

    async def send_mark(self, websocket: object, name: str) -> bool:
        self.down(partial(self.mark, name), "mark")
        return self.open

    async def send_clear(self, websocket: object) -> bool:
        self.down(self.clear, "clear")
        return self.open

    async def send_reset_vad(self, websocket: object) -> bool:
        self.down(self.vad.reset, "reset_vad")
        return self.open

    def play(self, seconds: float, item: str | None, clip: str | None) -> None:
        if not self.open:
            return
        now = self.world.now
        if self.queued_until < now:
            self.queued_until = now
            self.world.audible_from = now
            self.world.spans.append([now, now])
        self.world.heard(item or clip, now, seconds)
        self.queued_until += seconds
        self.world.audible_until = self.queued_until
        self.world.spans[-1][1] = self.queued_until
        if self.idle is not None:
            self.idle.cancel()
            self.idle = None
        if not self.active and self.watch is None:
            self.watch = self.world.loop.call_later(PLAYOUT_WATCH_S, self.became_active)
        if self.drain is not None:
            self.drain.cancel()
        self.drain = self.world.loop.call_at(self.queued_until, self.drained)

    def became_active(self) -> None:
        self.watch = None
        if not self.active:
            self.active = True
            self.up(TelephonyPlayoutEvent(True))

    def drained(self) -> None:
        self.drain = None
        marks, self.marks = self.marks, []
        for name in marks:
            self.up(TelephonyMarkReceived(name))
        self.idle = self.world.loop.call_later(PLAYOUT_TAIL_S, self.went_idle)

    def went_idle(self) -> None:
        self.idle = None
        if self.active and self.queued_until <= self.world.now:
            self.active = False
            self.up(TelephonyPlayoutEvent(False))

    def mark(self, name: str) -> None:
        if self.queued_until > self.world.now:
            self.marks.append(name)
        else:
            self.up(TelephonyMarkReceived(name))

    def clear(self) -> None:
        self.marks.clear()
        if self.queued_until > self.world.now:
            self.stop_playout()
            self.idle = self.world.loop.call_later(PLAYOUT_TAIL_S, self.went_idle)

    def stop_playout(self) -> None:
        if self.drain is not None:
            self.drain.cancel()
            self.drain = None
        if self.queued_until > self.world.now:
            self.queued_until = self.world.now
            self.world.audible_until = self.world.now
            self.world.cut_span()

    async def microphone(self) -> None:
        started = self.world.now
        self.up(TelephonyStreamStarted(stream_id="sim", voice_events=True, echo_free_input=False))
        while self.open:
            speaking = self.world.speaking
            payload = self.speech_payload() if speaking else self.silence
            self.up(TelephonyMediaReceived(payload, int((self.world.now - started) * 1000), "caller"))
            for _ in range(int(FRAME_SECONDS * 1000) // APM_CHUNK_MS):
                if event := self.vad.observe(speaking, APM_CHUNK_MS):
                    self.up(TelephonyCallerVadEvent(event))
            await asyncio.sleep(FRAME_SECONDS)


class World:
    engine = VoiceEngineEnum.REALTIME

    def __init__(self, scenario: Scenario, loop: SimulatedLoop) -> None:
        self.scenario = scenario
        self.loop = loop
        self.clock = SimulatedClock(loop)
        self.streams: dict[str, random.Random] = {}
        self.frame_starts: list[float] = []
        self.forwarding = 0
        self.sending_item: str | None = None
        self.speaking = False
        self.turn_complete = True
        self.spoken: list[tuple[float, float, str]] = []
        self.turn_starts: list[float] = []
        self.turn_ends: list[float] = []
        self.spans: list[list[float]] = []
        self.items: dict[str, tuple[float, float]] = {}
        self.clips: dict[str, HeardSourceEnum] = {}
        self.clip_turns: dict[str, int] = {}
        self.unfinished_clips: set[str] = set()
        self.answer_cuts = 0
        self.item_responses: dict[str, str] = {}
        self.response_origins: dict[str, ResponseOrigin | None] = {}
        self.continuation_links: dict[str, ProviderLink] = {}
        self.continuations_counted_as_requested: list[tuple[float, ProviderLink]] = []
        self.narrations: set[str] = set()
        self.knowledge: Counter[str] = Counter()
        self.audible_from = 0.0
        self.audible_until = 0.0
        self.hung_up_at: float | None = None
        self.engine_ended_at: float | None = None
        self.unplayed_at_close = 0.0
        self.abandoned_between_sessions: list[float] = []
        self.transcribed: list[tuple[float, str]] = []
        self.emitted = ""
        self.commands: list[tuple[float, str]] = []
        self.frames: list[dict] = []
        self.sent_rows: list[tuple[float, int, str, str]] = []
        self.published: list[tuple[float, object]] = []
        self.row_clock = 0
        self.compensations: Counter[str] = Counter()
        self.faults: Counter[str] = Counter()
        self.error_logs: list[str] = []
        self.violations: list[Violation] = []
        self.tasks: set[asyncio.Task] = set()
        self.links: list[ProviderLink] = []
        self.fake = SimulatedYandex(self)
        self.knowledge_base = SimulatedKnowledge(self)
        self.client: Browser | Carrier = Browser(self) if scenario.leg == "web" else Carrier(self)
        self.handler: WebCallHandler | CallWebSocketHandler | None = None
        self.scorer = self.score_window

    @property
    def now(self) -> float:
        return self.loop.time()

    def violation(self, kind: str, detail: str) -> None:
        self.violations.append(Violation(kind, round(self.now, 3), detail))

    def spawn(self, coroutine) -> asyncio.Task:
        task = self.loop.create_task(coroutine)
        self.tasks.add(task)
        return task

    def stream(self, name: str) -> random.Random:
        if name not in self.streams:
            self.streams[name] = random.Random(f"{name}:{self.scenario.seed}")
        return self.streams[name]

    def uuid(self) -> UUID:
        return UUID(int=self.stream("uuid").getrandbits(128), version=4)

    def client_delay(self, kind: str) -> float:
        return self.scenario.client_network + self.stream(f"client-network:{kind}").expovariate(250.0)

    def provider_delay(self, kind: str) -> float:
        return self.scenario.provider.network + self.stream(f"provider-network:{kind}").expovariate(250.0)

    def reply_ms(self) -> int:
        low, high = self.scenario.provider.reply_ms
        return self.stream("reply-length").randint(low, high)

    def draw_native_search(self) -> NativeSearchEnum | None:
        knowledge = self.scenario.knowledge
        if knowledge is None:
            return None
        rng = self.stream("native-search")
        if rng.random() >= knowledge.native_search:
            return None
        return NativeSearchEnum.NARRATED if rng.random() < NARRATED_SHARE else NativeSearchEnum.EMPTY

    def search_ms(self) -> int:
        rng = self.stream("native-search-time")
        return round(draw(rng, rng.choices(SEARCH_SECONDS, SEARCH_WEIGHTS)[0]) * 1000)

    def narration_ms(self) -> int:
        return self.stream("narration-length").randint(*NARRATION_MS)

    def heard(self, label: str | None, now: float, seconds: float) -> None:
        if label is None:
            return
        first, total = self.items.get(label, (now, 0.0))
        self.items[label] = (first, total + seconds)

    def label_clip(self, source: HeardSourceEnum, caller_turn: int) -> str:
        label = f"ours-{len(self.clips) + 1}"
        self.clips[label] = source
        self.clip_turns[label] = caller_turn
        return label

    def answer_turn(self, label: str) -> int | None:
        if label in self.clips:
            return self.clip_turns[label]
        origin = self.response_origins.get(self.item_responses.get(label, ""))
        return None if origin is None else origin.caller_turn

    def is_answer(self, label: str) -> bool:
        if label in self.clips:
            return self.clips[label] in ANSWER_SOURCES and label not in self.unfinished_clips
        return label not in self.narrations

    def answers_between(self, start: float, end: float) -> list[tuple[float, str]]:
        return sorted(
            (first, label)
            for label, (first, seconds) in self.items.items()
            if start < first < end and seconds >= ANSWER_MIN_SECONDS and self.is_answer(label)
        )

    def narrations_between(self, start: float, end: float) -> list[float]:
        return sorted(
            first
            for label, (first, seconds) in self.items.items()
            if label in self.narrations and start < first < end and seconds >= ANSWER_MIN_SECONDS
        )

    def awaiting_the_answer(self, since: float) -> bool:
        narrated = self.narrations_between(since, self.now + FRAME_SECONDS)
        if not narrated:
            return False
        return not any(first > narrated[0] for first, _ in self.answers_between(since, self.now + FRAME_SECONDS))

    def draw_fault(self) -> FaultEnum | None:
        rng = self.stream("fault")
        for fault, rate in self.scenario.faults:
            if rate and rng.random() < rate:
                return fault
        return None

    def register_speech_frame(self) -> int:
        self.frame_starts.append(self.now)
        return len(self.frame_starts)

    def frame_id_of(self, pcm: bytes) -> int:
        frame_id = self.client.frame_id_of(pcm)
        return frame_id if frame_id <= len(self.frame_starts) else 0

    def word_frames(self, start: float, end: float) -> range:
        first = max(1, bisect.bisect_right(self.frame_starts, start - FRAME_SECONDS + DELIVERY_EPSILON) + 1)
        last = bisect.bisect_left(self.frame_starts, end - DELIVERY_EPSILON)
        return range(first, max(first, last + 1))

    def take_heard_words(self, link: ProviderLink) -> str:
        taken = []
        buffered = link.buffered
        newest = max(buffered, default=0)
        captured_until = self.frame_starts[-1] + FRAME_SECONDS if self.frame_starts else 0.0
        while link.heard_words < len(self.spoken):
            start, end, word = self.spoken[link.heard_words]
            if end > captured_until + DELIVERY_EPSILON:
                break
            frames = self.word_frames(start, end)
            if frames and sum(frame in buffered for frame in frames) * 2 >= len(frames):
                taken.append(word)
            elif frames and frames[-1] > newest:
                break
            link.heard_words += 1
        buffered.clear()
        return " ".join(taken)

    def take_emitted(self) -> str:
        words, self.emitted = self.emitted, ""
        return words

    async def connect(self, url: str, headers: dict) -> EngineEnd:
        requested = self.now
        await asyncio.sleep(draw(self.stream("connect"), CONNECT_SECONDS))
        link = ProviderLink(self)
        link.opened_at = requested
        self.links.append(link)
        self.spawn(self.fake._handler(link.peer))
        return link.engine

    def score_window(self, frames: tuple[bytes, ...], rate: int, threshold: float) -> EndOfUtterance:
        raise AssertionError("a simulated endpoint score is drawn by the world")

    async def to_thread(self, function, /, *args, **kwargs):
        if function is self.scorer:
            return await self.score(args[2])
        return function(*args, **kwargs)

    async def score(self, threshold: float) -> EndOfUtterance:
        rng = self.stream("eou")
        complete = self.turn_complete != (rng.random() < self.scenario.eou_misfire)
        probability = rng.uniform(threshold, 0.995) if complete else rng.uniform(0.003, threshold * 0.9)
        await asyncio.sleep(draw(rng, self.scenario.eou_latency))
        return EndOfUtterance(probability >= threshold, probability)

    async def synthesize(
        self,
        text: str,
        voice: str,
        amplua: str,
        sample_rate: int,
        timeout: float,
    ) -> SynthesizedSpeech:
        rng = self.stream("tts")
        await asyncio.sleep(draw(rng, self.scenario.tts_latency))
        if rng.random() < self.scenario.tts_failure:
            raise SimulatedOutage("speech synthesis is down")
        return line_speech(text, sample_rate)

    async def record_cost(self, *args) -> None:
        await asyncio.sleep(draw(self.stream("cost"), COST_SECONDS))

    async def record_usage(self, completion: object) -> None:
        await asyncio.sleep(draw(self.stream("cost"), COST_SECONDS))

    async def persist_row(self, row: object, message: object, replaces_open_turn: bool) -> tuple:
        await asyncio.sleep(draw(self.stream("cost"), COST_SECONDS))
        self.row_clock += 1
        updated_at = SIMULATED_EPOCH + timedelta(microseconds=self.row_clock)
        row.updated_at = updated_at
        return row, updated_at, replaces_open_turn

    async def publish(self, workspace_id: object, event: object) -> None:
        self.published.append((self.now, event))

    def loop_error(self, loop: asyncio.AbstractEventLoop, context: dict) -> None:
        error = context.get("exception")
        if not isinstance(error, SimulatedOutage):
            self.violation("crash", f"{context.get('message')}: {error!r}")

    def patches(self) -> ExitStack:
        stack = ExitStack()
        if self.scenario.knowledge is None:
            stack.enter_context(patch.object(ToolDispatcher, "build_tools", AsyncMock(return_value=[])))
        else:
            knowledge = self.knowledge_base
            stack.enter_context(patch.object(ToolDispatcher, "build_tools", knowledge_tools))
            stack.enter_context(patch.object(control_plane, "get_knowledge_backend", Mock(return_value=knowledge)))
            stack.enter_context(patch.object(control_plane, "kb_answer_agent", SimpleNamespace(run=knowledge.check)))
        stack.enter_context(patch.object(control_plane, "score_caller_window", self.scorer))
        stack.enter_context(patch.object(control_plane, "uuid4", self.uuid))
        stack.enter_context(patch.object(control_plane, "synthesize_timed_line", self.synthesize))
        stack.enter_context(patch.object(control_plane, "transcribe_clip", clip_recognizer(())))
        stack.enter_context(patch.object(control_plane, "connect_realtime_ws", self.connect))
        stack.enter_context(patch.object(CostService, "record_cost", self.record_cost))
        stack.enter_context(patch.object(asyncio, "to_thread", self.to_thread))
        stack.enter_context(patch.object(CONFIG, "MANUAL_REPLY_DELAY_MS", PRODUCTION_REPLY_DELAY_MS))
        stack.enter_context(patch.object(call_module, "db_context", no_database))
        stack.enter_context(patch.object(call_module, "capture_call_billing", AsyncMock(side_effect=billed_now)))
        stack.enter_context(patch.object(call_module, "persist_call_record", AsyncMock()))
        stack.enter_context(patch.object(call_module, "kick_webhook_dispatch", AsyncMock()))
        stack.enter_context(patch.object(call_module, "publish_workspace_event", self.publish))
        stack.enter_context(patch.object(call_module, "publish_whisper_availability", AsyncMock()))
        stack.enter_context(patch.object(call_module, "emit_attributed_conversion", AsyncMock(return_value=False)))
        stack.enter_context(patch.object(call_module, "CallSessionService", LeasedSession))
        return stack

    def cut_span(self) -> None:
        if self.spans and self.spans[-1][1] > self.now:
            self.spans[-1][1] = self.now

    def first_audible_after(self, moment: float) -> float | None:
        return min((max(start, moment) for start, end in self.spans if end > moment), default=None)

    def heard_since(self, moment: float) -> bool:
        first = self.first_audible_after(moment)
        return first is not None and first <= self.now

    def quiet_for(self) -> float:
        return max(0.0, self.now - self.audible_until)

    def audible_for(self) -> float:
        return self.now - self.audible_from if self.audible_until > self.now else 0.0

    async def until(self, ready, timeout: float) -> bool:
        deadline = self.now + timeout
        while self.client.open and self.now < deadline:
            if ready():
                return True
            await asyncio.sleep(POLL_SECONDS)
        return self.client.open and ready()

    async def say(self, turn: CallerTurn) -> None:
        start = self.now
        self.turn_starts.append(start)
        self.turn_complete = False
        pieces = len(turn.segments)
        bounds = [round(index * len(turn.words) / pieces) for index in range(pieces + 1)]
        moment = start
        for index, segment in enumerate(turn.segments):
            share = turn.words[bounds[index] : bounds[index + 1]]
            for position, word in enumerate(share):
                self.spoken.append(
                    (moment + segment * position / len(share), moment + segment * (position + 1) / len(share), word)
                )
            moment += segment + (turn.pauses[index] if index < len(turn.pauses) else 0.0)
        for index, segment in enumerate(turn.segments):
            self.speaking = True
            await asyncio.sleep(segment)
            self.speaking = False
            if index < len(turn.pauses):
                await asyncio.sleep(turn.pauses[index])
        self.turn_complete = True
        self.turn_ends.append(self.now)

    async def caller(self) -> None:
        scenario = self.scenario
        for index, turn in enumerate(scenario.turns):
            since = self.turn_ends[-1] if self.turn_ends else 0.0
            if index == 0 and not scenario.greeting:
                await asyncio.sleep(turn.lead)
            elif turn.barge_after is not None:
                await self.until(lambda turn=turn: self.audible_for() >= turn.barge_after, scenario.patience)
            else:
                await self.until(
                    lambda since=since, turn=turn: (
                        self.heard_since(since)
                        and self.quiet_for() >= turn.lead
                        and not self.awaiting_the_answer(since)
                    ),
                    scenario.patience,
                )
            if not self.client.open:
                return
            await self.say(turn)
        since = self.turn_ends[-1]
        await self.until(
            lambda: (
                self.heard_since(since)
                and self.quiet_for() >= scenario.hangup_lead
                and not self.awaiting_the_answer(since)
            ),
            scenario.patience,
        )
        if self.client.open:
            self.hung_up_at = self.now
            self.client.hang_up()


class NativeRecognition:
    def __init__(self, world: "NativeWorld") -> None:
        self.world = world
        self.buffered: set[int] = set()
        self.heard_words = 0
        self.finished = asyncio.Event()

    async def send(self, pcm: bytes) -> None:
        registered, frame = self.world.native_pcm[id(pcm)]
        assert registered is pcm
        if frame:
            self.buffered.add(frame)

    async def finish(self) -> None:
        self.finished.set()

    async def __aiter__(self):
        await self.finished.wait()
        frames = sorted(self.buffered)
        words = self.world.take_heard_words(self)
        timing = self.world.scenario.provider
        rng = self.world.stream("native-recognition")
        delay = timing.slow_transcription if rng.random() < timing.slow_share else timing.transcription
        await asyncio.sleep(draw(rng, delay))
        self.world.native.append({"kind": "recognition", "at": self.world.now, "frames": frames, "text": words})
        if words:
            yield TranscriptUpdate(words, True)


class NativeWorld(World):
    engine = VoiceEngineEnum.CASCADE

    def __init__(self, scenario: Scenario, loop: SimulatedLoop) -> None:
        super().__init__(scenario, loop)
        self.native: list[dict] = []
        self.native_pcm: dict[int, tuple[bytes, int]] = {}
        self.native_speech: dict[int, SpeechWord] = {}
        self.native_word_items: dict[str, tuple[int, ...]] = {}
        self.native_lengths: dict[str, float] = {}
        self.native_playout: list[tuple[float, float, str]] = []
        self.native_question_turns: dict[float, int] = {}

    def open(self, sample_rate: int, timeout: float) -> NativeRecognition:
        assert sample_rate == PROVIDER_RATE
        return NativeRecognition(self)

    async def generate(self, **request) -> ChatCompletion:
        reply = self.handler.provider_ws.reply
        self.native.append(
            {
                "kind": "generation",
                "at": self.now,
                "response_id": reply.identity,
                "origin": {"generation": reply.origin.generation, "caller_turn": reply.origin.caller_turn},
                "request": copy.deepcopy(request),
                "history": [
                    {"speaker": row.speaker.value, "text": row.content, "interrupted": row.interrupted}
                    for row in self.handler.state.messages
                ],
            }
        )
        await asyncio.sleep(draw(self.stream("native-generation"), self.scenario.provider.text))
        question = next(
            (message["content"] for message in reversed(request["messages"]) if message["role"] == "user"),
            "",
        )
        speech = GREETING if question == "Начни разговор с заданной первой реплики." else f"Ваш вопрос: {question}."
        return ChatCompletion.model_validate(
            {
                "id": f"chatcmpl_{self.uuid().hex}",
                "object": "chat.completion",
                "created": 0,
                "model": CONFIG.VOICE_ANSWER_MODEL,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": f"call_{self.uuid().hex}",
                                    "type": "function",
                                    "function": {
                                        "name": cascade.CONVERSATION_TURN_TOOL_NAME,
                                        "arguments": orjson.dumps(
                                            {"action": "stay", "actions": [], "intent": "question", "speech": speech}
                                        ).decode(),
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": len(speech), "total_tokens": 100 + len(speech)},
            }
        )

    async def stream_speech(self, fragments, voice, role, rate, timeout, usage):
        item = self.handler.provider_ws.reply.item_id
        async for text in fragments:
            usage.submitted_characters += len(text)
            await asyncio.sleep(draw(self.stream("native-synthesis"), self.scenario.provider.first_audio))
            frames = max(len(text.split()), round(self.reply_ms() / (FRAME_SECONDS * 1000)))
            words = text.split()
            codes = []
            for index, word in enumerate(words):
                start = (index * frames + len(words) - 1) // len(words)
                end = ((index + 1) * frames + len(words) - 1) // len(words)
                codes.append(
                    self.speech_code(
                        SpeechWord(word, round(start * FRAME_SECONDS * 1000), round(end * FRAME_SECONDS * 1000))
                    )
                )
            self.native_word_items[item] = tuple(codes)
            for index in range(frames):
                code = codes[min(len(words) - 1, index * len(words) // frames)]
                pcm = struct.pack("<h", code) * round(rate * FRAME_SECONDS)
                usage.received_bytes += len(pcm)
                yield pcm
                await asyncio.sleep(FRAME_SECONDS / self.scenario.provider.stream_speed)
        usage.completed = True

    def speech_code(self, word: SpeechWord) -> int:
        code = max(self.native_speech, default=NATIVE_CODE_START - NATIVE_CODE_STEP) + NATIVE_CODE_STEP
        while code < NATIVE_CODE_LIMIT:
            transformed = native_code(code, CARRIER_RATE)
            if all(
                abs(transformed - native_code(known, CARRIER_RATE)) > 2 * NATIVE_CODE_TOLERANCE
                for known in self.native_speech
            ):
                self.native_speech[code] = word
                return code
            code += NATIVE_CODE_STEP
        raise ValueError("Native simulation speech codebook exhausted")

    def recognized_words(self, pcm: bytes, rate: int) -> tuple[SpeechWord, ...]:
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.int32)
        words = []
        for code, word in self.native_speech.items():
            start, end = word.start_ms * rate // 1000, word.end_ms * rate // 1000
            if end > len(samples) or end <= start:
                continue
            matched = np.count_nonzero(np.abs(samples[start:end] - native_code(code, rate)) <= NATIVE_CODE_TOLERANCE)
            if matched >= (end - start) * NATIVE_WORD_COVERAGE:
                words.append(word)
        return tuple(sorted(words, key=lambda word: word.start_ms))

    async def recognize_clip(self, pcm: bytes, rate: int):
        yield self.recognized_words(pcm, rate)

    def heard_since(self, moment: float) -> bool:
        if not self.turn_ends:
            return super().heard_since(moment)
        self.native_question_turns[moment] = self.handler._cp_caller_turns
        return self.question_answered(moment, self.now + FRAME_SECONDS)

    def question_answered(self, finished: float, until: float) -> bool:
        caller_turn = self.native_question_turns.get(finished)
        return any(
            caller_turn is not None and self.answer_turn(label) == caller_turn
            for _, label in self.answers_between(finished, until)
        )

    def heard(self, label: str | None, now: float, seconds: float) -> None:
        super().heard(label, now, seconds)
        if label is not None:
            queued = self.client.next_start if isinstance(self.client, Browser) else self.client.queued_until
            start = max(now, queued)
            self.native_playout.append((start, start + seconds, label))

    def stop_playout(self) -> None:
        self.native_playout = [
            (start, min(end, self.now), label) for start, end, label in self.native_playout if start < self.now
        ]

    def played(self, label: str) -> float:
        return sum(max(0, min(end, self.now) - start) for start, end, item in self.native_playout if item == label)

    def is_answer(self, label: str) -> bool:
        if label in self.clips:
            return super().is_answer(label)
        origin = self.response_origins.get(self.item_responses.get(label, ""))
        return (
            origin is not None
            and origin.completion_status is CompletionStatusEnum.COMPLETED
            and self.played(label) + DELIVERY_EPSILON >= self.native_lengths.get(label, float("inf"))
        )

    def stop_client(self, stop: Callable[[], None]) -> None:
        self.stop_playout()
        stop()

    async def close_client(self, close) -> None:
        self.stop_playout()
        await close()

    def patches(self) -> ExitStack:
        stack = super().patches()
        stack.enter_context(patch.object(cascade, "uuid4", self.uuid))
        stack.enter_context(patch.object(cascade, "get_speech_transcriber", Mock(return_value=self)))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.generate)))
        stack.enter_context(patch.object(cascade, "get_yandex_vector_store_client", Mock(return_value=client)))
        stack.enter_context(patch.object(cascade, "stream_speech", self.stream_speech))
        stack.enter_context(patch.object(control_plane, "transcribe_clip", self.recognize_clip))
        stack.enter_context(patch.object(CostService, "record_estimate", self.record_cost))
        stops = ("stop", "disconnect", "hang_up") if isinstance(self.client, Browser) else ("stop_playout", "hang_up")
        for name in stops:
            stack.enter_context(patch.object(self.client, name, partial(self.stop_client, getattr(self.client, name))))
        if isinstance(self.client, Carrier):
            stack.enter_context(patch.object(self.client, "close", partial(self.close_client, self.client.close)))
        return stack


def native_code(code: int, rate: int) -> int:
    if rate == PROVIDER_RATE:
        return code
    if rate == CARRIER_RATE:
        return struct.unpack("<h", ulaw2lin(lin2ulaw(struct.pack("<h", code))))[0]
    raise ValueError(f"Unknown native simulation recognition rate: {rate}")


def line_speech(text: str, sample_rate: int) -> SynthesizedSpeech:
    return SynthesizedSpeech(b"\x00\x00" * (sample_rate * len(text) * LINE_MS_PER_CHAR // 1000), ())


def warm_spoken_lines(handler: WebCallHandler) -> None:
    config = handler.assistant_config
    for text in handler._cp_spoken_lines_to_warm(config):
        SPOKEN_LINES.put(handler._cp_spoken_line_key(text, config), line_speech(text, handler._cp_audio_rate))


def web_handler(world: World) -> WebCallHandler:
    session = f"sim-{world.scenario.seed}"
    handler = make_web_handler(
        session_id=session,
        state=WebCallState(session_id=session),
        clock=world.clock,
        _cp_provider_vad_forced=False,
    )
    if world.scenario.greeting:
        handler.assistant_config = handler.assistant_config.model_copy(
            update={"first_message_mode": FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST, "first_message": GREETING}
        )
    del handler.send_to_browser
    handler.websocket = world.client
    handler.voice_probe = GroundTruthProbe()
    return engine_under_simulation(world, handler)


def engine_under_simulation(
    world: World,
    handler: WebCallHandler | CallWebSocketHandler,
) -> WebCallHandler | CallWebSocketHandler:
    handler.realtime = CascadeProvider() if world.engine is VoiceEngineEnum.CASCADE else YandexRealtimeProvider()
    handler._control_task = None
    handler._routed_this_utterance = False
    if world.engine is VoiceEngineEnum.REALTIME:
        handler._launch_control_decision = Mock()
    else:
        send = handler.realtime.send
        send_audio = handler.realtime.send_audio
        dispatch = handler._cp_dispatch_provider_event

        async def send_tracked(session, command):
            world.commands.append((world.now, command["type"]))
            await send(session, command)

        async def audio_tracked(session, pcm):
            world.native_pcm[id(pcm)] = (pcm, world.forwarding)
            await send_audio(session, pcm)

        async def dispatch_tracked(event):
            kind = event["type"]
            recorded = copy.deepcopy(event)
            if kind == "response.audio.delta":
                recorded["audio_bytes"] = base64_size(recorded.pop("delta"))
            world.native.append({"kind": "event", "at": world.now, "event": recorded})
            if kind == "response.audio.delta":
                item = event["item_id"]
                world.item_responses[item] = event["response_id"]
                world.native_lengths[item] = world.native_lengths.get(item, 0) + base64_size(event["delta"]) / (
                    PROVIDER_RATE * 2
                )
            if kind == TRANSCRIPTION_COMPLETED and event["transcript"]:
                world.transcribed.append((world.now, event["transcript"]))
            await dispatch(event)
            if kind == "response.created":
                identity = event["response"]["id"]
                world.response_origins[identity] = handler._cp_response_origins[identity]

        handler.realtime.send = send_tracked
        handler.realtime.send_audio = audio_tracked
        handler._cp_dispatch_provider_event = dispatch_tracked
    forward = handler._cp_leg_forward_caller_pcm
    play = handler._cp_play_pcm
    note_started = handler._cp_note_response_started
    deliver = handler._cp_deliver_off_band_answer

    async def forward_tracked(pcm: bytes, rate: int) -> None:
        world.forwarding = world.frame_id_of(pcm)
        await forward(pcm, rate)

    async def play_labelled(
        speech: SynthesizedSpeech,
        rate: int,
        text: str,
        origin: ResponseOrigin | None,
        source: HeardSourceEnum,
        continuation: asyncio.Task | None,
    ) -> bool:
        turn = origin.caller_turn if origin is not None else handler._cp_caller_turns
        token = SPEAKING_CLIP.set(world.label_clip(source, turn))
        try:
            return await play(speech, rate, text, origin, source, continuation)
        finally:
            SPEAKING_CLIP.reset(token)

    async def deliver_tracked(
        ws: object,
        origin: tuple[int, int],
        query: str,
        prepared: control_plane.Playable,
        source: str,
    ) -> bool:
        clips, cuts = len(world.clips), world.answer_cuts
        delivered = await deliver(ws, origin, query, prepared, source)
        if world.answer_cuts > cuts:
            world.unfinished_clips.update(list(world.clips)[clips:])
        return delivered

    def note_started_tracked(response_id: str | None) -> None:
        counted = handler.turn.reply_requests_outstanding > 0
        note_started(response_id)
        if response_id is None:
            return
        world.response_origins[response_id] = (handler._cp_response_origins or {}).get(response_id)
        link = world.continuation_links.get(response_id)
        if counted and link is not None:
            world.continuations_counted_as_requested.append((world.now, link))

    handler._cp_leg_forward_caller_pcm = forward_tracked
    handler._cp_play_pcm = play_labelled
    handler._cp_note_response_started = note_started_tracked
    handler._cp_deliver_off_band_answer = deliver_tracked
    return handler


def telephony_handler(world: World) -> CallWebSocketHandler:
    handler = make_call_handler(call_id=f"sim-{world.scenario.seed}", state=CallState(), clock=world.clock)
    update = {"recording_enabled": False}
    if world.scenario.greeting:
        update |= {"first_message_mode": FirstMessageModeEnum.ASSISTANT_SPEAKS_FIRST, "first_message": GREETING}
    handler.assistant_config = handler.assistant_config.model_copy(update=update)
    handler.owning_config = handler.assistant_config
    handler.call.call_sid = f"sim-{world.scenario.seed}"
    carrier = world.client
    handler.websocket = carrier
    handler.telephony.parse_event = lambda message: message
    handler.telephony.send_audio = carrier.send_audio
    handler.telephony.send_mark = carrier.send_mark
    handler.telephony.send_clear = carrier.send_clear
    handler.telephony.send_reset_vad = carrier.send_reset_vad
    handler._persist_reserved_call_message = world.persist_row
    handler._cp_record_response_usage = world.record_usage
    handler._persist_call_safe = AsyncMock()
    handler._persist_turn_tape_safe = AsyncMock()
    handler._save_recording = AsyncMock()
    handler._bill_and_settle = AsyncMock()
    handler._run_post_call_analysis = AsyncMock()
    handler._end_call_session = AsyncMock()
    handler._broadcast_and_notify = AsyncMock()
    handler.register_whisper_listener = AsyncMock()
    handler.unregister_whisper_listener = AsyncMock()
    audio_delta = handler.handle_audio_delta
    injected_chunk = handler._cp_send_audio_chunk

    async def provider_audio(response: dict) -> None:
        world.sending_item = response.get("item_id")
        await audio_delta(response)

    async def injected_audio(pcm: bytes, rate: int) -> bool:
        world.sending_item = None
        return await injected_chunk(pcm, rate)

    handler.handle_audio_delta = provider_audio
    handler._cp_send_audio_chunk = injected_audio
    return engine_under_simulation(world, handler)


async def run_call(world: World) -> None:
    web = world.scenario.leg == "web"
    handler = web_handler(world) if web else telephony_handler(world)
    world.handler = handler
    if world.scenario.warm_lines:
        warm_spoken_lines(handler)
    world.spawn(world.client.microphone())
    world.spawn(world.caller())
    try:
        await asyncio.wait_for(handler.handle_session() if web else handler.handle_call(), HORIZON_SECONDS)
    except TimeoutError:
        world.violation("hang", f"the session outlived {HORIZON_SECONDS:.0f} simulated seconds")
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
        world.violation("crash", "the call handler raised CancelledError while nothing cancelled it")
    except Exception as error:
        world.violation("crash", f"the call handler raised {error!r}")
    for task in world.tasks:
        task.cancel()
    await asyncio.gather(*world.tasks, return_exceptions=True)
    await asyncio.sleep(SETTLE_SECONDS)
    current = asyncio.current_task()
    leaked = [task for task in asyncio.all_tasks() if task is not current and not task.done()]
    if leaked:
        world.violation("leaked_task", ", ".join(sorted(task.get_coro().__qualname__ for task in leaked)))


def turn_windows(world: World) -> list[tuple[float, float, float]]:
    ended = min(moment for moment in (world.hung_up_at, world.engine_ended_at, world.now) if moment is not None)
    windows = []
    for index, finished in enumerate(world.turn_ends):
        following = world.turn_starts[index + 1] if index + 1 < len(world.turn_starts) else ended
        windows.append((world.turn_starts[index], finished, min(following, ended)))
    return windows


def reply_gaps(world: World) -> list[float]:
    gaps = []
    for _, finished, window in turn_windows(world):
        heard = world.first_audible_after(finished)
        if heard is not None and heard <= window:
            gaps.append(round(heard - finished, 3))
        elif window - finished >= LIVENESS_DEADLINE:
            gaps.append(round(window - finished, 3))
    return gaps


def check_liveness(world: World) -> None:
    tape = world.handler.tape.to_list()
    for start, finished, window in turn_windows(world):
        heard = world.first_audible_after(finished)
        waited = (heard if heard is not None and heard <= window else window) - finished
        if waited <= LIVENESS_DEADLINE or (heard is None and window - finished < LIVENESS_DEADLINE):
            continue
        span = [entry for entry in tape if start <= entry["at_ms"] / 1000 <= finished + LIVENESS_DEADLINE]
        commits = [entry for entry in span if entry["kind"] == "commit"]
        confirmed = any(entry["kind"] == "confirm" for entry in span)
        provisional = bool(commits) and all(entry["provisional"] for entry in commits) and not confirmed
        kind = "provisional_turn_unheard" if provisional else "unheard_caller"
        world.violation(kind, f"the caller waited {waited:.1f} s for any answer")


def check_single_answer(world: World) -> None:
    for index, (_, finished, following) in enumerate(turn_windows(world)):
        heard = world.answers_between(finished, following)
        labels = [label for _, label in heard]
        over_ours, before_ours = [], []
        for began, ours in heard:
            if ours not in world.clips:
                continue
            turn = world.answer_turn(ours)
            for first, label in heard:
                if label == ours or world.answer_turn(label) != turn:
                    continue
                if first > began:
                    over_ours.append(label)
                elif label not in world.clips:
                    before_ours.append(label)
        if over_ours:
            world.violation("answer_over_ours", f"caller turn {index + 1} heard {over_ours} after our answer began")
        elif before_ours:
            world.violation("ours_over_an_answer", f"caller turn {index + 1} heard our answer after {before_ours}")
        elif len(heard) > 1:
            world.violation("double_answer", f"caller turn {index + 1} earned {len(heard)} answers: {sorted(labels)}")


def check_narrations_answered(world: World) -> None:
    turns = world.scenario.turns
    for index, (_, finished, following) in enumerate(turn_windows(world)):
        narrated = world.narrations_between(finished, following)
        if not narrated or any(first > narrated[0] for first, _ in world.answers_between(finished, following)):
            continue
        if index + 1 < len(world.turn_starts) and turns[index + 1].barge_after is not None:
            continue
        reconnected = any(narrated[0] < link.opened_at < following for link in world.links[1:])
        miscounted = any(
            narrated[0] <= moment < following and link.lost_requests
            for moment, link in world.continuations_counted_as_requested
        )
        if reconnected:
            kind = "narration_unanswered_after_reconnect"
        elif miscounted:
            kind = "narration_unanswered_after_a_lost_request"
        else:
            kind = "narration_unanswered"
        world.violation(kind, f"caller turn {index + 1} heard only the lookup that began at {narrated[0]:.2f} s")


def check_transcript(world: World) -> None:
    if world.scenario.leg == "web":
        check_browser_transcript(world)
    else:
        check_dashboard_transcript(world)
    check_caller_words(world)


def check_dashboard_transcript(world: World) -> None:
    latest: dict[int, tuple[datetime, str, str]] = {}
    for _, event in world.published:
        message = getattr(event, "message", None)
        if message is None or message.sequence is None:
            continue
        revision = message.updated_at or SIMULATED_EPOCH
        for token in MACHINERY_TOKENS:
            if token in message.message:
                world.violation("machinery_shown", f"{token!r} in {message.message[:80]!r}")
        current = latest.get(message.sequence)
        if current is None or revision >= current[0]:
            latest[message.sequence] = (revision, message.speaker.value, message.message)
    shown = {sequence: (speaker, content) for sequence, (_, speaker, content) in latest.items()}
    kept = {message.sequence: (message.speaker.value, message.content) for message in world.handler.state.messages}
    if shown != kept:
        world.violation("transcript_divergence", f"dashboard={shown} server={kept}")


def check_browser_transcript(world: World) -> None:
    handler = world.handler
    shown: dict[int, tuple[str, str]] = {}
    for frame in world.frames:
        if frame.get("type") != "transcript":
            continue
        text = frame.get("text") or ""
        for token in MACHINERY_TOKENS:
            if token in text:
                world.violation("machinery_shown", f"{token!r} in {text[:80]!r}")
        shown[frame["sequence"]] = (frame["speaker"], text)
    kept = {
        index: (SPEAKER_LABELS.get(message.speaker, message.speaker.value), message.content)
        for index, message in enumerate(handler.state.messages)
    }
    if world.hung_up_at is None:
        if shown != kept:
            world.violation("transcript_divergence", f"browser={shown} server={kept}")
    else:
        settled = world.hung_up_at - world.scenario.client_network - IN_FLIGHT_SECONDS
        allowed: dict[int, list[tuple[str, str]]] = {}
        for moment, sequence, speaker, content in world.sent_rows:
            if moment <= settled:
                allowed[sequence] = [(speaker, content)]
            elif sequence in allowed:
                allowed[sequence].append((speaker, content))
        stale = {
            sequence: (shown.get(sequence), versions)
            for sequence, versions in allowed.items()
            if shown.get(sequence) not in versions
        }
        if stale:
            world.violation("transcript_divergence", f"browser shows a superseded row: {stale}")


def check_caller_words(world: World) -> None:
    callers = [message.content for message in world.handler.state.messages if message.speaker is SpeakerEnum.CALLER]
    rejected = [entry["raw"] for entry in world.handler.tape.to_list() if entry["kind"] == "reject"]
    ended = min(moment for moment in (world.hung_up_at, world.engine_ended_at, world.now) if moment is not None)
    for moment, words in world.transcribed:
        if moment >= ended - 1.0:
            continue
        holders = [text for text in callers if words in text]
        if not holders:
            kind = (
                "caller_words_rejected_as_ambiguous" if any(words in raw for raw in rejected) else "caller_words_lost"
            )
            world.violation(kind, f"{words!r} never reached the transcript {callers}")
        elif len(holders) > 1 and len(words.split()) >= DUPLICATE_MIN_WORDS:
            world.violation("caller_words_duplicated", f"{words!r} in {len(holders)} rows")


def check_own_lines(world: World) -> None:
    if world.unplayed_at_close > CUT_TOLERANCE_SECONDS:
        world.violation("cut_own_line", f"the engine hung up with {world.unplayed_at_close:.2f} s of its line unplayed")
    for moment in world.abandoned_between_sessions:
        world.violation("gave_up_during_reconnect", f"the session was abandoned at {moment:.3f} s between sessions")


def check_tripwires(world: World) -> None:
    for kind, count in world.compensations.items():
        if kind.startswith("invariant_"):
            world.violation("tripwire", f"{kind} x{count}")
    if world.fake.unknown_item_deletes:
        world.violation("unknown_item_deleted", f"x{world.fake.unknown_item_deletes}")
    creates = sum(1 for _, kind in world.commands if kind == "response.create")
    commits = sum(1 for _, kind in world.commands if kind == "input_audio_buffer.commit")
    ceiling = 2 * (commits + 1) + sum(world.compensations.values()) + 2
    if creates > ceiling:
        world.violation("redrive_runaway", f"{creates} reply requests for {commits} commits")


def check_native(world: NativeWorld) -> None:
    ended = min(moment for moment in (world.hung_up_at, world.engine_ended_at, world.now) if moment is not None)
    caller = " ".join(row.content for row in world.handler.state.messages if row.speaker is SpeakerEnum.CALLER)
    admitted = {frame for _, frame in world.native_pcm.values() if frame}
    forwarded, lost = Counter(), Counter()
    for start, end, word in world.spoken:
        if end >= ended - 1:
            continue
        frames = world.word_frames(start, end)
        (forwarded if frames and sum(frame in admitted for frame in frames) * 2 >= len(frames) else lost)[word] += 1
    if lost:
        world.violation("pre_admission_speech_loss", f"spoken words absent at the adapter frontier: {dict(lost)}")
    events = [entry["event"] for entry in world.native if entry["kind"] == "event"]
    recognized = Counter(
        word for event in events if event["type"] == TRANSCRIPTION_COMPLETED for word in event["transcript"].split()
    )
    missing = forwarded - recognized
    if missing:
        world.violation("native_recognition_lost", f"adapter-admitted words absent from recognition: {dict(missing)}")
    missing = (forwarded & recognized) - Counter(caller.split())
    if missing:
        world.violation("native_history_lost", f"recognized words absent from canonical history: {dict(missing)}")
    world.native.append(
        {
            "kind": "intake",
            "admitted_frames": sorted(admitted),
            "forwarded_words": dict(forwarded),
            "pre_admission_words": dict(lost),
            "recognized_words": dict(recognized),
        }
    )
    created = {
        event["response"]["id"]: event["response"]["origin"] for event in events if event["type"] == "response.created"
    }
    for entry in world.native:
        if entry["kind"] == "generation" and entry["origin"] != created.get(entry["response_id"]):
            world.violation("native_origin_changed", f"generation {entry['response_id']} lost its captured origin")
    for index, (_, finished, following) in enumerate(turn_windows(world)):
        if index + 1 < len(world.scenario.turns) and world.scenario.turns[index + 1].barge_after is not None:
            continue
        if not world.question_answered(finished, following):
            world.violation("native_answer_unheard", f"caller trajectory {index + 1} had no completed drained answer")
    playback = []
    for item, identity in world.item_responses.items():
        origin = world.response_origins.get(identity)
        played = world.played(item)
        history = origin.history if origin is not None else None
        complete = world.is_answer(item)
        expected = " ".join(
            world.native_speech[code].text
            for code in world.native_word_items.get(item, ())
            if world.native_speech[code].end_ms <= played * 1000 + DELIVERY_EPSILON
        )
        if (
            played >= control_plane.MIN_RECOVERY_AUDIO_SECONDS
            and not complete
            and (history is None or not history.interrupted or history.content != expected)
        ):
            world.violation(
                "native_interrupted_history_lost",
                f"heard partial {item} has no verified interrupted history",
            )
        playback.append(
            {
                "item_id": item,
                "response_id": identity,
                "played_seconds": played,
                "complete": complete,
                "origin": created.get(identity),
                "text": history.content if history is not None else "",
                "interrupted": history.interrupted if history is not None else False,
                "expected_heard_text": expected,
            }
        )
    world.native.append(
        {
            "kind": "result",
            "question_turns": [
                {"finished": finished, "caller_turn": caller_turn}
                for finished, caller_turn in world.native_question_turns.items()
            ],
            "playback": playback,
            "history": [
                {"speaker": row.speaker.value, "text": row.content, "interrupted": row.interrupted}
                for row in world.handler.state.messages
            ],
        }
    )


async def simulated_call(world: World) -> SimulationOutcome:
    await run_call(world)
    gaps = reply_gaps(world)
    check_liveness(world)
    check_single_answer(world)
    check_narrations_answered(world)
    check_transcript(world)
    check_own_lines(world)
    check_tripwires(world)
    if isinstance(world, NativeWorld):
        check_native(world)
    return outcome(world, gaps)


def knowledge_heard(world: World) -> Counter[str]:
    heard = Counter(world.knowledge)
    for label, (_, seconds) in world.items.items():
        if seconds < ANSWER_MIN_SECONDS:
            continue
        if label in world.narrations:
            heard["narration_heard"] += 1
        elif world.clips.get(label) is HeardSourceEnum.OFF_BAND_ANSWER:
            heard["our_answer_cut" if label in world.unfinished_clips else "our_answer_heard"] += 1
    return heard


def outcome(world: World, gaps: list[float]) -> SimulationOutcome:
    return SimulationOutcome(
        engine=world.engine,
        scenario=world.scenario,
        violations=world.violations,
        virtual_seconds=round(world.now, 3),
        reply_gaps=gaps,
        compensations=world.compensations,
        faults=world.faults,
        commands=Counter(kind for _, kind in world.commands),
        knowledge=knowledge_heard(world),
        tape=world.handler.tape.to_list() if world.handler is not None else [],
        native=world.native if isinstance(world, NativeWorld) else [],
    )


def simulate(seed: int, leg: str, cancel_on_uncommitted_audio: bool) -> SimulationOutcome:
    return simulate_engine(seed, leg, VoiceEngineEnum.REALTIME, cancel_on_uncommitted_audio)


def simulate_engine(
    seed: int,
    leg: str,
    engine: VoiceEngineEnum,
    cancel_on_uncommitted_audio: bool,
) -> SimulationOutcome:
    loop = SimulatedLoop()
    scenario = make_scenario(seed, leg)
    scenario = replace(scenario, shape=replace(scenario.shape, cancel_on_uncommitted_audio=cancel_on_uncommitted_audio))
    match engine:
        case VoiceEngineEnum.REALTIME:
            world = World(scenario, loop)
        case VoiceEngineEnum.CASCADE:
            world = NativeWorld(scenario, loop)
        case _:
            raise ValueError(f"Unknown simulation engine: {engine}")
    capture = LogCapture(world)
    SPOKEN_LINES.clear()
    root = logging.getLogger()
    root.addHandler(capture)
    loop.set_exception_handler(world.loop_error)
    try:
        with world.patches():
            try:
                return loop.run_until_complete(simulated_call(world))
            except SimulationStalled as stalled:
                pending = sorted(task.get_coro().__qualname__ for task in asyncio.all_tasks(loop) if not task.done())
                world.violation("stall", f"{stalled}: {', '.join(pending)}")
                return outcome(world, [])
    finally:
        SPOKEN_LINES.clear()
        root.removeHandler(capture)
        for task in asyncio.all_tasks(loop):
            task.cancel()
        loop.close()
