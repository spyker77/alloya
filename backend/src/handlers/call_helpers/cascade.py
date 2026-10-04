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

from src.ai.control import ControlOutcome
from src.ai.conversation_turn import (
    CONVERSATION_TURN_POLICY,
    CONVERSATION_TURN_TOOL_NAME,
    ConversationTurn,
    conversation_turn_schema,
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
from src.enums.telephony import CallerIntentEnum
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import MANUAL_RESUME_AFTER_COMMIT_MS
from src.handlers.call_helpers.conversation_context import AnchoredItems, chat_messages
from src.handlers.call_helpers.provider import CONTEXT_PREFIX
from src.handlers.call_helpers.response_lifecycle import CompletionStatusEnum, ReplyRequestOrigin
from src.handlers.call_helpers.session import wire_tools
from src.infrastructure.speechkit import StreamingSynthesisUsage, stream_speech
from src.infrastructure.transcription import get_speech_transcriber
from src.infrastructure.yandex import get_yandex_vector_store_client, yandex_model_uri

logger = logging.getLogger(__name__)

CASCADE_RATE = 24000
CASCADE_REPLY_TIMEOUT = 30.0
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


class CascadeHost(Protocol):
    clock: ConversationClock
    provider_ws: object | None
    _cp_label: str
    _cp_conversation_cost_category: CostCategoryEnum

    def _cp_reply_request_origin(self) -> ReplyRequestOrigin: ...
    def _cp_turn_settled(self) -> bool: ...
    def _cp_composed_reply_is_current(self, response_id: str) -> bool: ...
    async def _cp_admit_composed_reply(self, response_id: str, settled_at_request: bool) -> bool: ...
    async def _cp_composed_route(self, response_id: str) -> ControlOutcome | None: ...
    def _cp_composed_context(self, generation: int, anchored: Sequence[AnchoredItems]) -> list[dict]: ...
    async def _cp_composed_evidence(self) -> tuple[str, str] | None: ...
    def _cp_composed_action_state(self) -> dict: ...
    def _cp_history_length(self) -> int: ...
    def _cp_bind_caller_input(self, identity: str) -> None: ...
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
    incomplete: bool = False
    committed: asyncio.Event = field(default_factory=asyncio.Event)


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


def bounded_inputs(inputs: list[dict]) -> list[dict]:
    kept = list(inputs)
    if len(orjson.dumps(kept)) > CASCADE_CONTEXT_LIMIT:
        for index, item in enumerate(kept):
            if item.get("type") == "function_call_output" and str(item.get("call_id", "")).startswith("receipt_"):
                receipt = orjson.loads(item["output"])
                if receipt.get("result") is not None:
                    kept[index] = {**item, "output": orjson.dumps({**receipt, "result": None}).decode()}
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
        self.configuration: dict = {}
        self.configuration_generation = host._cp_reply_request_origin().generation
        self.events: asyncio.Queue = asyncio.Queue(CASCADE_EVENT_QUEUE)
        self.input: CallerInput | None = None
        self.input_close_task: asyncio.Task | None = None
        self.recognized: asyncio.Task | None = None
        self.inputs: set[asyncio.Task] = set()
        self.replies: set[asyncio.Task] = set()
        self.publishing: set[asyncio.Task] = set()
        self.reply: ComposedReply | None = None
        self.anchored: list[AnchoredItems] = []
        self.calls: dict[str, dict] = {}
        self.model = VOICE_ANSWER_MODEL

    async def __aiter__(self):
        while self.state is ConversationStateEnum.OPEN:
            value = await self.events.get()
            if value is None:
                return
            event, consumed = value
            try:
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
                self.cancel_reply()
                reply = ComposedReply(
                    self.host._cp_reply_request_origin(),
                    self.host._cp_turn_settled(),
                    copy.deepcopy(self.configuration),
                    copy.deepcopy(event.get("response", {})),
                    self.recognized,
                    tuple(self.anchored),
                )
                self.reply = reply
                reply.task = asyncio.create_task(self.respond(reply))
                self.replies.add(reply.task)
                reply.task.add_done_callback(self.replies.discard)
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
            self.inputs.add(self.input.task)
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
        await self.host.clock.wait(MANUAL_RESUME_AFTER_COMMIT_MS / 1000)
        if self.state is ConversationStateEnum.OPEN and self.input is current:
            self.input = None
            current.committed.set()
            if current.frames.full():
                self.drop_input(current, "recognition backpressure")
            elif not current.incomplete:
                current.frames.put_nowait(None)

    def recognition_finished(self, task: asyncio.Task) -> None:
        self.inputs.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning(f"{self.host._cp_label} - streaming recognition failed", exc_info=error)

    def cancel_reply(self) -> None:
        if self.reply is not None and self.reply.task is not None and not self.reply.task.done():
            self.reply.cancelled = True
            if self.reply.started:
                self.reply.task.cancel()

    async def recognize(self, current: CallerInput) -> None:
        finished = False
        try:
            while not finished:
                finished = await self.recognize_segment(current)
        except Exception:
            self.drop_input(current, "recognition failed")
            logger.warning(f"{self.host._cp_label} - caller recognition incomplete", exc_info=True)
        finally:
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
            and self.host.provider_ws is self
            and self.reply is reply
            and not reply.cancelled
            and self.host._cp_composed_reply_is_current(reply.identity)
        )

    async def respond(self, reply: ComposedReply) -> None:
        status, error = CompletionStatusEnum.FAILED, None
        try:
            async with asyncio.timeout(CASCADE_REPLY_TIMEOUT):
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
                if not self.current(reply) or not await self.host._cp_admit_composed_reply(
                    reply.identity,
                    reply.settled_at_request,
                ):
                    raise StaleReply()
                reply.control = await self.host._cp_composed_route(reply.identity)
                if not self.current(reply):
                    raise StaleReply()
                if reply.control is None:
                    await self.generate(reply)
                status = CompletionStatusEnum.INCOMPLETE if reply.incomplete else CompletionStatusEnum.COMPLETED
        except StaleReply:
            status = CompletionStatusEnum.CANCELLED
        except asyncio.CancelledError:
            status = CompletionStatusEnum.CANCELLED
            raise
        except Exception:
            error = "Conversation generation failed"
            logger.exception(f"{self.host._cp_label} - composed reply failed")
        finally:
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
            await self.emit(
                {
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
                            "reason": "client_cancelled" if status is CompletionStatusEnum.CANCELLED else None,
                            "error": error,
                        },
                    },
                },
                False,
            )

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

    async def generate(self, reply: ComposedReply) -> None:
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
        if directive := reply.request.get("instructions"):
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
        confirmation = state["actions"]["callback_confirmation"]
        allow_silence = state["actions"]["callback_awaiting_caller"] or (
            confirmation is not None and not confirmation["delivered"]
        )
        messages = [
            {
                "role": "system",
                "content": reply.configuration["instructions"]
                + "\n\n"
                + CONVERSATION_TURN_POLICY
                + "\n\nТекущее состояние платформы: "
                + orjson.dumps(state).decode(),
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
                        "parameters": conversation_turn_schema(allow_silence),
                    },
                },
            ],
            tool_choice="required",
            parallel_tool_calls=False,
            reasoning_effort="none",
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
        turn, defer_speech = self.admit_turn(tool.function.arguments)
        reply.control = turn.outcome()
        reply.text = turn.speech
        if defer_speech:
            return
        text = reply.text
        if not text:
            return
        await self.emit(
            {
                "type": "response.output_text.delta",
                "response_id": reply.identity,
                "item_id": reply.item_id,
                "delta": text,
            },
            False,
        )

        async def text_stream():
            yield text

        first_chunk = True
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
                if first_chunk:
                    _, defer_speech = self.admit_turn(tool.function.arguments)
                    if defer_speech:
                        return
                    first_chunk = False
                await self.emit(
                    {
                        "type": "response.audio.delta",
                        "response_id": reply.identity,
                        "item_id": reply.item_id,
                        "delta": base64.b64encode(pcm).decode(),
                    },
                    False,
                )
        if not self.current(reply):
            raise StaleReply()

    def admit_turn(self, arguments: str) -> tuple[ConversationTurn, bool]:
        actions = self.host._cp_composed_action_state()
        confirmation = actions["callback_confirmation"]
        confirmation_pending = confirmation is not None and not confirmation["delivered"]
        turn = ConversationTurn.model_validate_json(
            arguments,
            context={"allow_silence": actions["callback_awaiting_caller"] or confirmation_pending},
        )
        return turn, confirmation_pending and turn.intent not in (CallerIntentEnum.HOLD, CallerIntentEnum.ASIDE)

    async def close(self) -> None:
        if self.state is ConversationStateEnum.CLOSED:
            return
        self.state = ConversationStateEnum.CLOSED
        if self.input is not None:
            self.input.space.set()
        tasks = self.inputs | self.replies | self.publishing
        if self.input_close_task is not None:
            tasks.add(self.input_close_task)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(asyncio.QueueFull):
            self.events.put_nowait(None)
