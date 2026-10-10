import asyncio
import base64
import contextlib
import copy
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol
from uuid import uuid4

import orjson
from pydantic import ValidationError

from src.ai.control import ControlOutcome
from src.ai.conversation_turn import (
    CONVERSATION_BASIS_INSTRUCTION,
    CONVERSATION_TURN_POLICY,
    CONVERSATION_TURN_TOOL_NAME,
    ConversationDecision,
    ConversationTurn,
    conversation_decision_schema,
)
from src.ai.models import (
    STREAMING_STT_MODEL,
    SYNTHESIS_CHARS_PER_REQUEST,
    SYNTHESIS_MODEL,
    VOICE_ANSWER_MODEL,
    Unit,
    stt_billed_seconds,
)
from src.ai.prompt_assembler import fence_tool_result
from src.ai.tool_call_parsing import FILE_SEARCH_TOOL_NAME
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import CallerIntentEnum, ControlAction, ConversationSpeechEnum
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import MANUAL_RESUME_AFTER_COMMIT_MS
from src.handlers.call_helpers.conversation_context import AnchoredItems, chat_messages
from src.handlers.call_helpers.provider import CONTEXT_PREFIX
from src.handlers.call_helpers.response_lifecycle import (
    CompletionFailureReasonEnum,
    CompletionStatusEnum,
    ReplyRequestOrigin,
)
from src.handlers.call_helpers.session import wire_tools
from src.infrastructure.speechkit import StreamingSynthesisUsage, stream_speech
from src.infrastructure.transcription import get_speech_transcriber
from src.infrastructure.yandex import get_yandex_vector_store_client, yandex_model_uri

logger = logging.getLogger(__name__)

CASCADE_RATE = 24000
CASCADE_REPLY_TIMEOUT = 30.0
CASCADE_TERMINAL_TIMEOUT = 5.0
CASCADE_RECOGNITION_DRAIN = 5.0
CASCADE_STREAM_SECONDS = 180
CASCADE_QUEUED_AUDIO_BYTES = CASCADE_RATE * 2 * 5
CASCADE_INPUT_WAIT = 0.5
CASCADE_FRAME_BYTES = CASCADE_RATE * 2
CASCADE_INPUT_FRAMES = 512
CASCADE_PENDING_INPUTS = 2
CASCADE_EVENT_QUEUE = 128
CASCADE_CONTEXT_LIMIT = 131072
CASCADE_REPLY_MAX_TOKENS = 500
CASCADE_TOOL_RESULT_LABEL = "Результат выполненного действия:"


class ConversationStateEnum(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class StaleReply(Exception):
    pass


@dataclass(frozen=True)
class KnowledgePrefetch:
    session: object
    origin: ReplyRequestOrigin
    store_id: str
    query: str
    task: asyncio.Task[str]

    def matches(self, session: object, origin: ReplyRequestOrigin, store_id: str | None, query: str) -> bool:
        return (
            self.session is session
            and self.origin == origin
            and self.store_id == store_id
            and self.query == query
            and not self.task.cancelled()
        )


class CascadeHost(Protocol):
    clock: ConversationClock
    provider_ws: object | None
    _cp_label: str
    _cp_conversation_cost_category: CostCategoryEnum
    _cp_vector_store_id: str | None

    def _cp_reply_request_origin(self) -> ReplyRequestOrigin: ...
    def _cp_turn_settled(self) -> bool: ...
    def _cp_composed_reply_is_current(self, response_id: str) -> bool: ...
    async def _cp_admit_composed_reply(
        self,
        response_id: str,
        settled_at_request: bool,
    ) -> ReplyRequestOrigin | None: ...
    async def _cp_composed_route(self, response_id: str) -> ControlOutcome | None: ...
    def _cp_composed_context(self, generation: int, anchored: Sequence[AnchoredItems]) -> list[dict]: ...
    async def _cp_composed_evidence(self) -> tuple[str, str] | None: ...
    def _cp_composed_action_state(self) -> dict: ...
    def _cp_history_length(self) -> int: ...
    def _cp_bind_caller_input(self, identity: str) -> None: ...
    def _cp_prepare_input_knowledge(self, session: object, transcript: str) -> KnowledgePrefetch | None: ...
    def _cp_record_vendor_cost(
        self,
        category: CostCategoryEnum,
        model: str,
        units: dict[Unit, float],
        detail: dict,
        known: bool,
    ) -> None: ...


@dataclass
class CallerInput:
    previous: asyncio.Task | None
    identity: str = field(default_factory=lambda: f"input_{uuid4().hex}")
    frames: asyncio.Queue[bytes | None] = field(default_factory=lambda: asyncio.Queue(CASCADE_INPUT_FRAMES))
    task: asyncio.Task | None = None
    queued_bytes: int = 0
    space: asyncio.Event = field(default_factory=asyncio.Event)
    text: list[str] = field(default_factory=list)
    partial: str = ""
    knowledge: KnowledgePrefetch | None = None
    incomplete: bool = False
    committed: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True)
class PreparedAnswer:
    turn: ConversationTurn
    origin: ReplyRequestOrigin


@dataclass(frozen=True)
class DecisionFeedback:
    origin: ReplyRequestOrigin
    errors: str


@dataclass
class ComposedReply:
    origin: ReplyRequestOrigin
    settled_at_request: bool
    configuration: dict
    request: dict
    recognized: asyncio.Task | None
    anchored: tuple[AnchoredItems, ...]
    identity: str = field(default_factory=lambda: f"resp_{uuid4().hex}")
    item_id: str = field(default_factory=lambda: f"item_{uuid4().hex}")
    text: str = ""
    output: list[dict] = field(default_factory=list)
    usage: dict | None = None
    synthesis: StreamingSynthesisUsage = field(default_factory=StreamingSynthesisUsage)
    task: asyncio.Task | None = None
    started: bool = False
    cancelled: bool = False
    generation_started: bool = False
    incomplete: bool = False
    control: ControlOutcome | None = None
    validation_feedback: DecisionFeedback | None = None
    pending_answer: PreparedAnswer | None = None


@dataclass
class PreparedAudio:
    event: dict
    reply: ComposedReply
    admitted: bool = False
    error: Exception | None = None


def bounded_inputs(inputs: list[dict]) -> list[dict]:
    kept = list(inputs)
    if len(orjson.dumps(kept)) > CASCADE_CONTEXT_LIMIT:
        for index, item in enumerate(kept):
            if item.get("type") == "tool_receipt" and item["result"] is not None:
                kept[index] = {**item, "result": None}
                if len(orjson.dumps(kept)) <= CASCADE_CONTEXT_LIMIT:
                    break
    while kept and len(orjson.dumps(kept)) > CASCADE_CONTEXT_LIMIT:
        kept.pop(0)
        while kept and kept[0].get("type") == "function_call_output":
            kept.pop(0)
    return kept


class CascadeSession:
    def __init__(self, host: CascadeHost) -> None:
        self.host = host
        self.state = ConversationStateEnum.OPEN
        self.failure: ConnectionError | None = None
        self.configuration: dict = {}
        self.configuration_generation = host._cp_reply_request_origin().generation
        self.events: asyncio.Queue[tuple[dict | PreparedAudio, asyncio.Event | None] | None] = asyncio.Queue(
            CASCADE_EVENT_QUEUE
        )
        self.input: CallerInput | None = None
        self.input_close_task: asyncio.Task | None = None
        self.recognized: asyncio.Task | None = None
        self.inputs: dict[asyncio.Task, CallerInput] = {}
        self.replies: set[asyncio.Task] = set()
        self.publishing: set[asyncio.Task] = set()
        self.reply: ComposedReply | None = None
        self.anchored: list[AnchoredItems] = []
        self.calls: dict[str, dict] = {}
        self.model = VOICE_ANSWER_MODEL

    async def __aiter__(self):
        while self.state is ConversationStateEnum.OPEN:
            if self.failure is not None:
                raise self.failure
            value = await self.events.get()
            if self.failure is not None:
                raise self.failure
            if value is None:
                return
            event, consumed = value
            try:
                if isinstance(event, PreparedAudio):
                    try:
                        event.admitted = self.admit_prepared(event.reply)
                    except Exception as exc:
                        event.error = exc
                    if event.admitted:
                        yield event.event
                else:
                    yield event
            finally:
                if consumed is not None:
                    consumed.set()

    async def emit(self, event: dict, wait: bool) -> None:
        if self.state is not ConversationStateEnum.OPEN:
            return
        consumed = asyncio.Event() if wait else None
        await self.events.put((event, consumed))
        if consumed is not None:
            await consumed.wait()

    def prepared_answer(self) -> PreparedAnswer | None:
        reply = self.reply
        if (
            reply is None
            or not self.current(reply)
            or reply.pending_answer is None
            or reply.configuration != self.configuration
            or reply.anchored != tuple(self.anchored)
        ):
            return None
        return reply.pending_answer

    def admit_prepared(self, reply: ComposedReply) -> bool:
        pending = self.prepared_answer()
        if self.reply is not reply or pending is None:
            raise StaleReply()
        _, deferred = self.admit_turn(pending.turn.model_dump_json())
        return not deferred

    async def emit_prepared(self, reply: ComposedReply, event: dict) -> bool:
        frame = PreparedAudio(event, reply)
        consumed = asyncio.Event()
        await self.events.put((frame, consumed))
        await consumed.wait()
        if frame.error is not None:
            raise frame.error
        return frame.admitted

    def publish(self, event: dict) -> None:
        if self.state is not ConversationStateEnum.OPEN:
            return
        try:
            self.events.put_nowait((event, None))
        except asyncio.QueueFull:
            task = asyncio.create_task(self.emit(event, False))
            self.publishing.add(task)
            task.add_done_callback(self.publishing.discard)

    async def send(self, event: dict) -> None:
        if self.state is not ConversationStateEnum.OPEN:
            raise ConnectionError("Conversation session is closed")
        if self.failure is not None:
            raise self.failure
        match event["type"]:
            case "session.update":
                generation = self.host._cp_reply_request_origin().generation
                if self.configuration_generation != generation:
                    self.cancel_reply()
                    self.anchored.clear()
                    self.calls.clear()
                self.configuration_generation = generation
                self.configuration = copy.deepcopy(event["session"])
                self.publish({"type": "session.updated", "session": event["session"]})
            case "input_audio_buffer.commit":
                if (current := self.input) is not None:
                    self.host._cp_bind_caller_input(current.identity)
                    self.cancel_input_close()
                    self.recognized = current.task
                    self.input_close_task = asyncio.create_task(self.finish_input(current))
            case "response.create":
                previous = self.reply
                reply = ComposedReply(
                    self.host._cp_reply_request_origin(),
                    self.host._cp_turn_settled(),
                    copy.deepcopy(self.configuration),
                    copy.deepcopy(event.get("response", {})),
                    self.recognized,
                    tuple(self.anchored),
                )
                if (
                    previous is not None
                    and not reply.request
                    and not reply.settled_at_request
                    and self.current(previous)
                    and previous.configuration == reply.configuration
                    and previous.anchored == reply.anchored
                ):
                    reply.request = copy.deepcopy(previous.request)
                if (
                    previous is not None
                    and (pending := self.prepared_answer()) is not None
                    and pending.origin == reply.origin
                    and event.get("response", {}) == {"tool_choice": "none", "continue_answer": True}
                ):
                    confirmation = self.host._cp_composed_action_state()["callback_confirmation"]
                    if confirmation is None or confirmation["delivered"]:
                        reply.pending_answer, previous.pending_answer = previous.pending_answer, None
                self.cancel_reply()
                if (
                    previous is not None
                    and previous.validation_feedback is not None
                    and previous.validation_feedback.origin == reply.origin
                    and previous.configuration == reply.configuration
                    and previous.anchored == reply.anchored
                ):
                    reply.validation_feedback = previous.validation_feedback
                self.reply = reply
                reply.task = asyncio.create_task(self.respond(reply))
                self.replies.add(reply.task)
                reply.task.add_done_callback(self.reply_finished)
            case "conversation.item.truncate":
                if self.reply is not None and self.reply.item_id == event["item_id"]:
                    self.cancel_reply()
            case "conversation.item.create":
                self.admit_item(event["item"])
            case _ as kind:
                raise ValueError(f"Unsupported conversation command: {kind}")

    def admit_item(self, item: dict) -> None:
        if item["type"] == "function_call_output":
            call = self.calls.get(item["call_id"])
            if call is not None:
                self.anchor((call, item))
            else:
                self.anchor(
                    (
                        {
                            "role": "user",
                            "content": f"{CONTEXT_PREFIX} {CASCADE_TOOL_RESULT_LABEL} {item['output']}",
                        },
                    )
                )
            return
        text = " ".join(part.get("text", "") for part in item.get("content", []))
        self.anchor(({"role": "user", "content": text},))

    def anchor(self, items: tuple[dict, ...]) -> None:
        self.anchored.append(AnchoredItems(self.host._cp_history_length(), items))
        while (
            len(self.anchored) > 1
            and len(orjson.dumps([entry.items for entry in self.anchored])) > CASCADE_CONTEXT_LIMIT
        ):
            self.anchored.pop(0)
            logger.warning(f"{self.host._cp_label} - composed context bound reached; oldest session item dropped")

    async def append(self, pcm: bytes) -> None:
        if self.state is not ConversationStateEnum.OPEN:
            raise ConnectionError("Conversation session is closed")
        if self.failure is not None:
            raise self.failure
        if not pcm:
            return
        if len(pcm) % 2 or len(pcm) > CASCADE_FRAME_BYTES:
            raise ValueError("Invalid PCM frame size")
        self.cancel_input_close()
        if self.input is None:
            self.input = CallerInput(self.recognized)
            if sum(not task.done() for task in self.inputs) >= CASCADE_PENDING_INPUTS:
                self.drop_input(self.input, "recognition backlog")
            self.input.task = asyncio.create_task(self.recognize(self.input))
            self.inputs[self.input.task] = self.input
            self.input.task.add_done_callback(self.recognition_finished)
        current = self.input
        try:
            async with asyncio.timeout(CASCADE_INPUT_WAIT):
                while current.queued_bytes + len(pcm) > CASCADE_QUEUED_AUDIO_BYTES or current.frames.full():
                    if current.incomplete or self.state is not ConversationStateEnum.OPEN:
                        return
                    current.space.clear()
                    await current.space.wait()
        except TimeoutError:
            self.drop_input(current, "recognition backpressure")
            return
        if current.incomplete or self.state is not ConversationStateEnum.OPEN:
            return
        current.frames.put_nowait(pcm)
        current.queued_bytes += len(pcm)

    def drop_input(self, current: CallerInput, reason: str) -> None:
        if current.incomplete:
            return
        current.incomplete = True
        while not current.frames.empty():
            current.frames.get_nowait()
        current.queued_bytes = 0
        current.frames.put_nowait(None)
        current.space.set()
        logger.warning(f"{self.host._cp_label} - caller input marked incomplete: {reason}")

    def cancel_input_close(self) -> None:
        if self.input_close_task is not None:
            self.input_close_task.cancel()

    async def finish_input(self, current: CallerInput) -> None:
        prepared = None
        if not current.incomplete:
            transcript = " ".join([*current.text, current.partial]).strip()
            if transcript:
                prepared = self.host._cp_prepare_input_knowledge(self, transcript)
                current.knowledge = prepared
        try:
            await self.host.clock.wait(MANUAL_RESUME_AFTER_COMMIT_MS / 1000)
            if self.state is ConversationStateEnum.OPEN and self.input is current:
                self.input = None
                current.committed.set()
                if current.frames.full():
                    self.drop_input(current, "recognition backpressure")
                elif not current.incomplete:
                    current.frames.put_nowait(None)
        except asyncio.CancelledError:
            if prepared is not None:
                prepared.task.cancel()
                if current.knowledge is prepared:
                    current.knowledge = None
            raise

    def take_input_knowledge(self, identity: str, origin: ReplyRequestOrigin, query: str) -> KnowledgePrefetch | None:
        current = next((item for item in self.inputs.values() if item.identity == identity), None)
        if current is None:
            return None
        prepared = current.knowledge
        if (
            prepared is None
            or not current.committed.is_set()
            or current.incomplete
            or self.input is not None
            or self.recognized is not current.task
            or self.state is not ConversationStateEnum.OPEN
            or self.host.provider_ws is not self
            or self.host._cp_reply_request_origin().generation != origin.generation
            or not prepared.matches(self, origin, self.host._cp_vector_store_id, query)
        ):
            return None
        current.knowledge = None
        return prepared

    def recognition_finished(self, task: asyncio.Task) -> None:
        self.inputs.pop(task, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning(f"{self.host._cp_label} - streaming recognition failed", exc_info=error)

    def cancel_reply(self) -> None:
        if self.reply is not None and self.reply.task is not None and not self.reply.task.done():
            self.reply.cancelled = True
            if self.reply.started:
                self.reply.task.cancel()

    def reply_finished(self, task: asyncio.Task) -> None:
        self.replies.discard(task)
        if not task.cancelled():
            task.exception()

    async def recognize(self, current: CallerInput) -> None:
        finished = False
        try:
            while not finished:
                finished = await self.recognize_segment(current)
        except Exception:
            self.drop_input(current, "recognition failed")
            logger.warning(f"{self.host._cp_label} - caller recognition incomplete", exc_info=True)
        finally:
            try:
                if self.state is ConversationStateEnum.OPEN:
                    await current.committed.wait()
                    if current.previous is not None:
                        await asyncio.wait({current.previous})
                    await self.emit(
                        {
                            "type": "conversation.item.input_audio_transcription.completed",
                            "item_id": current.identity,
                            "content_index": 0,
                            "transcript": " ".join(current.text),
                            "incomplete": current.incomplete or not finished,
                        },
                        True,
                    )
            finally:
                if current.knowledge is not None:
                    current.knowledge.task.cancel()
                    current.knowledge = None

    async def recognize_segment(self, current: CallerInput) -> bool:
        first = await current.frames.get()
        if first is None:
            return True
        loop = asyncio.get_running_loop()
        stream = get_speech_transcriber().open(CASCADE_RATE, CASCADE_STREAM_SECONDS + CASCADE_RECOGNITION_DRAIN)
        sent = 0
        finished = completed = False
        rotate_at = loop.time() + CASCADE_STREAM_SECONDS
        deadline = asyncio.timeout(CASCADE_STREAM_SECONDS + CASCADE_RECOGNITION_DRAIN)

        async def write() -> None:
            nonlocal sent, finished
            pcm: bytes | None = first
            while pcm is not None:
                current.queued_bytes -= len(pcm)
                current.space.set()
                sent += len(pcm)
                await stream.send(pcm)
                remaining = rotate_at - loop.time()
                if sent >= CASCADE_STREAM_SECONDS * CASCADE_RATE * 2 or remaining <= 0:
                    break
                try:
                    pcm = await asyncio.wait_for(current.frames.get(), remaining)
                except TimeoutError:
                    break
            finished = pcm is None
            deadline.reschedule(loop.time() + CASCADE_RECOGNITION_DRAIN)
            await stream.finish()

        try:
            async with deadline, asyncio.TaskGroup() as tasks:
                tasks.create_task(write())
                async for update in stream:
                    if update.is_final:
                        current.text.append(update.text)
                        current.partial = ""
                    else:
                        current.partial = update.text
            completed = True
            return finished
        finally:
            if sent:
                self.host._cp_record_vendor_cost(
                    CostCategoryEnum.SPEECH_RECOGNITION,
                    STREAMING_STT_MODEL,
                    {Unit.INPUT_AUDIO_SECOND: stt_billed_seconds(sent / (CASCADE_RATE * 2))},
                    {"input_id": current.identity, "submitted_audio_bytes": sent, "completed": completed},
                    True,
                )

    def current(self, reply: ComposedReply) -> bool:
        return (
            self.state is ConversationStateEnum.OPEN
            and self.failure is None
            and self.host.provider_ws is self
            and self.reply is reply
            and not reply.cancelled
            and self.host._cp_composed_reply_is_current(reply.identity)
        )

    async def respond(self, reply: ComposedReply) -> None:
        status, error = CompletionStatusEnum.FAILED, None
        failure = None
        origin = None
        loop = asyncio.get_running_loop()
        reply_deadline = loop.time() + CASCADE_REPLY_TIMEOUT
        body_timeout = asyncio.timeout_at(reply_deadline)
        try:
            async with body_timeout:
                await self.emit(
                    {
                        "type": "response.created",
                        "response": {
                            "id": reply.identity,
                            "origin": {"generation": reply.origin.generation, "caller_turn": reply.origin.caller_turn},
                        },
                    },
                    True,
                )
                reply.started = True
                if not self.current(reply):
                    raise StaleReply()
                if reply.recognized is not None:
                    await asyncio.wait({reply.recognized})
                if not self.current(reply):
                    raise StaleReply()
                reply.control = await self.host._cp_composed_route(reply.identity)
                if not self.current(reply):
                    raise StaleReply()
                origin = await self.host._cp_admit_composed_reply(reply.identity, reply.settled_at_request)
                if origin is None:
                    raise StaleReply()
                if reply.control is None:
                    await self.generate(reply, origin)
                status = CompletionStatusEnum.INCOMPLETE if reply.incomplete else CompletionStatusEnum.COMPLETED
        except StaleReply:
            status = CompletionStatusEnum.CANCELLED
        except asyncio.CancelledError:
            status = CompletionStatusEnum.CANCELLED
            raise
        except ValidationError as exc:
            feedback = orjson.dumps(
                [
                    {
                        "field": issue["loc"][0]
                        if issue["loc"] and issue["loc"][0] in ConversationDecision.model_fields
                        else "arguments",
                        "error": issue["msg"],
                    }
                    for issue in exc.errors(include_input=False, include_context=False, include_url=False)
                ]
            ).decode()
            if origin is not None:
                reply.validation_feedback = DecisionFeedback(origin, feedback)
            error = "Invalid conversation decision"
            logger.error(f"{self.host._cp_label} - invalid conversation decision: {feedback}")
        except Exception:
            if body_timeout.expired():
                failure = CompletionFailureReasonEnum.NATIVE_REPLY_DEADLINE_EXHAUSTED
            error = "Conversation reply deadline exhausted" if failure is not None else "Conversation generation failed"
            logger.exception(f"{self.host._cp_label} - composed reply failed")
        finally:
            if status is not CompletionStatusEnum.COMPLETED:
                reply.pending_answer = None
            self.record_reply(reply)
            output = list(reply.output)
            if reply.text:
                output.append(
                    {
                        "id": reply.item_id,
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_audio", "transcript": reply.text}],
                    }
                )
            completion = {
                "type": "response.done",
                "control": {
                    "action": reply.control.action,
                    "target": reply.control.target.model_dump(mode="json") if reply.control.target else None,
                    "actions": reply.control.actions,
                    "intent": reply.control.intent,
                }
                if status is CompletionStatusEnum.COMPLETED and reply.control is not None
                else None,
                "response": {
                    "id": reply.identity,
                    "status": status.value,
                    "output": output,
                    "usage": {},
                    "status_details": {
                        "reason": "client_cancelled" if status is CompletionStatusEnum.CANCELLED else failure,
                        "error": error,
                    },
                },
            }
            now = loop.time()
            terminal_deadline = now + CASCADE_TERMINAL_TIMEOUT
            if reply_deadline > now:
                terminal_deadline = min(reply_deadline, terminal_deadline)
            try:
                async with asyncio.timeout_at(terminal_deadline):
                    await self.emit(completion, status is not CompletionStatusEnum.CANCELLED)
            except Exception as exc:
                self.failure = ConnectionError("Conversation terminal delivery failed")
                logger.exception(f"{self.host._cp_label} - composed reply terminal delivery failed")
                with contextlib.suppress(asyncio.QueueFull):
                    self.events.put_nowait(None)
                if status is not CompletionStatusEnum.CANCELLED:
                    raise self.failure from exc

    def record_reply(self, reply: ComposedReply) -> None:
        if reply.generation_started:
            usage = reply.usage or {}
            cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
            input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
            known = all(type(value) is int and value >= 0 for value in (input_tokens, output_tokens, cached))
            known = known and cached <= input_tokens
            known = known and all(
                part.get("valid") is not False
                for part in (usage, usage.get("input_tokens_details") or {}, usage.get("output_tokens_details") or {})
            )
            self.host._cp_record_vendor_cost(
                self.host._cp_conversation_cost_category,
                self.model,
                {
                    Unit.INPUT_TEXT_TOKEN: input_tokens - cached,
                    Unit.CACHED_INPUT_TEXT_TOKEN: cached,
                    Unit.OUTPUT_TEXT_TOKEN: output_tokens,
                }
                if known
                else {},
                {"response_id": reply.identity},
                known,
            )
        if reply.synthesis.submitted_characters:
            self.host._cp_record_vendor_cost(
                CostCategoryEnum.SPEECH_SYNTHESIS,
                SYNTHESIS_MODEL,
                {Unit.SYNTHESIS_REQUEST: math.ceil(reply.synthesis.submitted_characters / SYNTHESIS_CHARS_PER_REQUEST)},
                {"response_id": reply.identity, "submitted_characters": reply.synthesis.submitted_characters},
                reply.synthesis.completed,
            )

    async def generate(self, reply: ComposedReply, origin: ReplyRequestOrigin) -> None:
        if reply.pending_answer is not None:
            turn, deferred = self.admit_turn(reply.pending_answer.turn.model_dump_json())
            reply.control = turn.outcome()
            if deferred:
                return
            reply.text = turn.speech
            await self.synthesize(reply, turn.model_dump_json())
            return
        if opening := reply.request.get("opening_line"):
            if reply.origin.caller_turn != 0:
                raise ValueError("An opening cannot replace a caller request")
            turn = ConversationTurn(
                action=ControlAction.STAY,
                actions=[],
                intent=CallerIntentEnum.OTHER,
                speech=opening,
            )
            reply.text = turn.speech
            reply.control = turn.outcome()
            await self.synthesize(reply, None)
            return
        inputs = self.host._cp_composed_context(reply.origin.generation, reply.anchored)
        evidence = await self.host._cp_composed_evidence()
        if not self.current(reply):
            raise StaleReply()
        if evidence is not None:
            query, found = evidence
            call_id = f"search_{uuid4().hex}"
            inputs.extend(
                [
                    {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": FILE_SEARCH_TOOL_NAME,
                        "arguments": orjson.dumps({"query": query}).decode(),
                    },
                    {"type": "function_call_output", "call_id": call_id, "output": fence_tool_result(found)},
                ]
            )
        if evidence := reply.request.get("evidence"):
            inputs.append({"role": "user", "content": f"{CONTEXT_PREFIX} {evidence}"})
        if not inputs:
            inputs.append({"role": "user", "content": "Начни разговор с заданной первой реплики."})
        directive = reply.request.get("instructions", "")
        if feedback := reply.validation_feedback:
            reply.validation_feedback = None
            directive = (
                directive + "\nИсправь формат предыдущей отклонённой попытки по схеме conversation_turn. "
                "Она не была произнесена и не выполнила действий. "
                "Сохрани текущую просьбу собеседника и состояние платформы. Ошибки проверки: " + feedback.errors
            ).strip()
        if directive:
            inputs.append({"role": "developer", "content": directive})
        inputs = bounded_inputs(inputs)
        if not inputs:
            raise ValueError("Conversation context exceeds the generation limit")
        tools = reply.configuration.get("tools", [])
        functions = [
            tool for tool in tools if tool.get("type") == "function" and tool.get("name") != FILE_SEARCH_TOOL_NAME
        ]
        if reply.request.get("tool_choice") == "none":
            functions = []
        if any(tool["name"] == CONVERSATION_TURN_TOOL_NAME for tool in functions):
            raise ValueError("An external tool cannot replace conversation control")
        state = {
            "assistant": reply.configuration["assistant"],
            "actions": self.host._cp_composed_action_state(),
        }
        messages = [
            {
                "role": "system",
                "content": reply.configuration["instructions"]
                + "\n\n"
                + CONVERSATION_TURN_POLICY
                + "\n\nТекущее состояние платформы: "
                + orjson.dumps(state).decode()
                + CONVERSATION_BASIS_INSTRUCTION,
            },
            *chat_messages(inputs),
        ]
        reply.generation_started = True
        response = await get_yandex_vector_store_client().chat.completions.create(
            model=yandex_model_uri(self.model),
            messages=messages,
            tools=[
                *(
                    {"type": "function", "function": {key: value for key, value in tool.items() if key != "type"}}
                    for tool in wire_tools(functions)
                ),
                {
                    "type": "function",
                    "function": {
                        "name": CONVERSATION_TURN_TOOL_NAME,
                        "description": "Следующий шаг разговора: реплика, управление или ожидание собеседника",
                        "parameters": conversation_decision_schema(self.speech_permission(state["actions"])),
                    },
                },
            ],
            tool_choice="required",
            parallel_tool_calls=False,
            reasoning_effort="low" if functions else "none",
            max_tokens=CASCADE_REPLY_MAX_TOKENS,
            store=False,
        )
        if response.usage is not None:
            usage = response.usage.model_dump(mode="json")
            reply.usage = {
                "input_tokens": usage.get("prompt_tokens"),
                "output_tokens": usage.get("completion_tokens"),
                "input_tokens_details": usage.get("prompt_tokens_details"),
                "output_tokens_details": usage.get("completion_tokens_details"),
            }
        if not self.current(reply):
            raise StaleReply()
        choice = response.choices[0]
        message = choice.message
        if choice.finish_reason != "tool_calls" or not message.tool_calls or message.refusal:
            reply.incomplete = True
            return
        if len(message.tool_calls) != 1 or (message.content and message.content.strip()):
            raise ValueError("A reply must choose exactly one outcome without accompanying speech")
        tool = message.tool_calls[0]
        if tool.function.name != CONVERSATION_TURN_TOOL_NAME:
            if tool.function.name not in {function["name"] for function in functions}:
                raise ValueError("Tool is outside the captured catalog")
            call = {
                "type": "function_call",
                "call_id": tool.id,
                "name": tool.function.name,
                "arguments": tool.function.arguments,
            }
            self.calls[tool.id] = call
            reply.output.append(call)
            return
        decision = ConversationDecision.model_validate_json(
            tool.function.arguments,
            context=self.turn_validation_context(self.host._cp_composed_action_state()),
        )
        arguments = decision.model_dump_json(exclude={"basis"})
        turn, defer_speech = self.admit_turn(arguments)
        reply.control = turn.outcome()
        if turn.actions and turn.speech:
            reply.pending_answer = PreparedAnswer(turn.model_copy(update={"actions": []}), origin)
            return
        reply.text = turn.speech
        if defer_speech:
            return
        await self.synthesize(reply, arguments)

    async def synthesize(self, reply: ComposedReply, arguments: str | None) -> None:
        text = reply.text
        if not text:
            return
        prepared = reply.pending_answer is not None
        text_event = {
            "type": "response.output_text.delta",
            "response_id": reply.identity,
            "item_id": reply.item_id,
            "delta": text,
        }
        if not prepared:
            await self.emit(text_event, False)

        async def text_stream():
            yield text

        first_chunk = True
        try:
            async with contextlib.aclosing(
                stream_speech(
                    text_stream(),
                    reply.configuration["voice"],
                    reply.configuration["amplua"],
                    CASCADE_RATE,
                    CASCADE_REPLY_TIMEOUT,
                    reply.synthesis,
                )
            ) as speech:
                async for pcm in speech:
                    if not self.current(reply):
                        raise StaleReply()
                    audio_event = {
                        "type": "response.audio.delta",
                        "response_id": reply.identity,
                        "item_id": reply.item_id,
                        "delta": base64.b64encode(pcm).decode(),
                    }
                    if first_chunk and prepared:
                        if not await self.emit_prepared(reply, audio_event):
                            return
                        first_chunk = False
                        reply.pending_answer = None
                        await self.emit(text_event, False)
                        continue
                    if first_chunk:
                        if arguments is not None:
                            _, defer_speech = self.admit_turn(arguments)
                            if defer_speech:
                                return
                        first_chunk = False
                    await self.emit(audio_event, False)
            if not self.current(reply):
                raise StaleReply()
        finally:
            if first_chunk and prepared:
                reply.text = ""

    def admit_turn(self, arguments: str) -> tuple[ConversationTurn, bool]:
        actions = self.host._cp_composed_action_state()
        confirmation = actions["callback_confirmation"]
        confirmation_pending = confirmation is not None and not confirmation["delivered"]
        turn = ConversationTurn.model_validate_json(
            arguments,
            context=self.turn_validation_context(actions),
        )
        return turn, confirmation_pending and turn.intent not in (CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE)

    def turn_validation_context(self, actions: dict) -> dict:
        return {
            "speech_permission": self.speech_permission(actions),
            "tool_names": frozenset(tool["name"] for tool in self.configuration["tools"]),
        }

    def speech_permission(self, actions: dict) -> ConversationSpeechEnum:
        confirmation = actions["callback_confirmation"]
        if actions["callback_awaiting_caller"] or (confirmation is not None and not confirmation["delivered"]):
            return ConversationSpeechEnum.ANSWER_ONLY
        if confirmation is not None:
            return ConversationSpeechEnum.OPTIONAL
        return ConversationSpeechEnum.REQUIRED

    async def close(self) -> None:
        if self.state is ConversationStateEnum.CLOSED:
            return
        self.state = ConversationStateEnum.CLOSED
        if self.input is not None:
            self.input.space.set()
        tasks = set(self.inputs) | self.replies | self.publishing
        if self.input_close_task is not None:
            tasks.add(self.input_close_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(asyncio.QueueFull):
            self.events.put_nowait(None)
