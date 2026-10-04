import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.enums.telephony import CallDirectionEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.caller_vad import CallerVoiceProbe
from src.handlers.call_helpers.cascade import CascadeSession
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import NOISE_SUPPRESSION
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import EventDispatcher
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.provider import provider_event
from src.handlers.call_helpers.realtime_provider import CascadeProvider
from src.handlers.call_helpers.speech_gate import SpeechGate
from src.handlers.call_helpers.state import (
    CallState,
    HangupState,
    TaskState,
    TurnLatencyTracker,
)
from src.handlers.call_helpers.telephony.base import TelephonyProvider
from src.handlers.call_helpers.tool_classification import NO_TOOLS, ToolClassification
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.handlers.web_call import WebCallHandler, WebCallState
from src.models.call import Call
from src.models.call_session import CallSession
from src.schemas.call import AssistantConfig


def make_call_row(**overrides) -> Call:
    fields = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "assistant_id": uuid4(),
        "direction": CallDirectionEnum.INCOMING,
        "called_number": "+70001234567",
        "outgoing_number": "+70007654321",
        "call_variables": None,
        "parent_call_id": None,
    }
    return Call(**{**fields, **overrides})


def make_assistant_config(**overrides) -> AssistantConfig:
    fields = {
        "workspace_id": uuid4(),
        "name": "Тест",
        "system_prompt": "Ты — ассистент.",
        "raw_system_prompt": "Ты — ассистент.",
        "voice": YandexVoiceEnum.SOFIA,
        "amplua": YandexAmpluaEnum.CASUAL,
    }
    return AssistantConfig(**{**fields, **overrides})


def make_telephony_provider() -> MagicMock:
    provider = MagicMock(spec=TelephonyProvider)
    provider.stream_id = "MZ_test"
    provider.frames_received = 0
    provider.send_audio = AsyncMock(return_value=True)
    provider.send_mark = AsyncMock(return_value=True)
    provider.send_clear = AsyncMock(return_value=True)
    provider.send_reset_vad = AsyncMock(return_value=True)
    return provider


def make_initialized_call_handler() -> CallWebSocketHandler:
    call = make_call_row()
    return CallWebSocketHandler(
        str(call.id), call, AsyncMock(), make_assistant_config(), make_telephony_provider(), AsyncMock(), CallSession()
    )


def make_initialized_web_handler() -> WebCallHandler:
    return WebCallHandler(AsyncMock(), make_assistant_config(), uuid4(), uuid4())


class DrivenClock(ConversationClock):
    def __init__(self) -> None:
        self.time = 0.0
        self.on_wait = None
        super().__init__()

    def now(self) -> float:
        return self.time

    def advance(self, seconds: float) -> None:
        self.time += seconds

    async def wait(self, seconds: float) -> None:
        self.time += seconds
        if self.on_wait is not None:
            await self.on_wait(seconds)
        await asyncio.sleep(0)


def make_call_handler(**overrides) -> CallWebSocketHandler:
    handler = object.__new__(CallWebSocketHandler)
    handler.call_id = overrides.pop("call_id", "test-call")
    handler.call = make_call_row()
    handler.websocket = AsyncMock()
    handler.assistant_config = make_assistant_config()
    handler.assistant_config = overrides.pop("assistant_config", handler.assistant_config)
    handler.telephony = make_telephony_provider()
    handler.telephony_control = AsyncMock()
    handler.live_manager = AsyncMock()
    handler.system_message = ""
    handler.state = overrides.pop("state", CallState())
    handler._transcript_write_lock = asyncio.Lock()
    handler.hangup_state = HangupState()
    handler.tasks = TaskState()
    handler.realtime = CascadeProvider()
    handler.active_assistant_id = overrides.pop("active_assistant_id", handler.call.assistant_id)
    handler.clock = overrides.pop("clock", ConversationClock())
    handler.turn = TurnEngine(handler.clock.now)
    handler.tools_executor = CallToolsExecutor(handler)
    handler.tool_runner = ToolCallRunner(
        lambda call, is_current: handler.handle_tool_call(call, is_current),
        "Call test-call",
        lambda: handler.tools_executor.generation,
        handler._cp_capture_tool_authority,
    )
    handler.lifecycle_manager = CallLifecycleManager(handler)
    handler.dtmf_handler = CallDTMFHandler(handler)
    handler._cp_init_caller_turns()
    handler.call_session = None
    handler.pcm_mirror_warned = set()
    handler.handover_transcriber = None
    handler.handover_offsets = {}
    handler.event_dispatcher = EventDispatcher("Conversation")
    handler._setup_event_handlers()
    handler.recorder = None
    handler.provider_ws = AsyncMock()
    handler.provider_ws.recognized = None
    handler.provider_ws.state.name = "OPEN"
    handler.owning_config = handler.assistant_config
    for name, value in overrides.items():
        setattr(handler, name, value)
    return handler


def make_web_handler(**overrides) -> WebCallHandler:
    session_id = overrides.pop("session_id", "test-web")
    handler = object.__new__(WebCallHandler)
    handler.session_id = session_id
    handler.state = overrides.pop("state", WebCallState(session_id=session_id))
    handler.assistant_config = make_assistant_config(system_prompt="", raw_system_prompt="")
    handler.assistant_config = overrides.pop("assistant_config", handler.assistant_config)
    handler.assistant_id = overrides.pop("assistant_id", uuid4())
    handler.websocket = AsyncMock()
    handler.user_id = uuid4()
    handler.system_message = handler.assistant_config.system_prompt
    handler.tools = NO_TOOLS
    handler.realtime = CascadeProvider()
    handler.clock = overrides.pop("clock", ConversationClock())
    handler.turn = TurnEngine(handler.clock.now)
    handler._cp_init_caller_turns()
    handler.voice_probe = CallerVoiceProbe(gate=SpeechGate(NOISE_SUPPRESSION.RATE, None))
    handler.turn_latency = TurnLatencyTracker()
    handler.tool_runner = ToolCallRunner(
        lambda call, is_current: handler._handle_tool_call(call, is_current),
        f"Web call {session_id}",
        lambda: handler.dispatcher.generation,
        handler._cp_capture_tool_authority,
    )
    handler.dispatcher = ToolDispatcher(
        ctx=ToolContext(
            caller_direction=None,
            assistant_config=handler.assistant_config,
            assistant_id=handler.assistant_id,
            session_id=session_id,
            test_mode=True,
        ),
        transcript=handler.state.messages,
    )
    handler.provider_ws = AsyncMock()
    handler.provider_ws.recognized = None
    handler.provider_ws.state.name = "OPEN"
    handler.send_to_browser = AsyncMock(return_value=True)
    handler.ending_task = None
    for name, value in overrides.items():
        setattr(handler, name, value)
    return handler


async def drain_handlers(handlers: list[CallWebSocketHandler | WebCallHandler]) -> None:
    pending = set()
    admitted = set()
    for handler in handlers:
        handler.state.finalized = True
        handler._cp_stop_self_speech()
        pending.update(value for value in vars(handler).values() if isinstance(value, asyncio.Future))
        pending.update(handler._caller_side_tasks or ())
        pending.update(handler._cp_inference_tasks or ())
        if isinstance(handler, CallWebSocketHandler):
            pending.update(value for value in vars(handler.tasks).values() if isinstance(value, asyncio.Future))
        admitted.update(handler.tool_runner._in_flight)
        admitted.update(handler._cp_history_tasks or ())
        admitted.update(handler._cp_cost_tasks or ())
    for task in pending:
        if not task.done():
            task.cancel()
    results = await asyncio.gather(*pending, return_exceptions=True)
    for handler in handlers:
        tools = set(handler.tool_runner._in_flight)
        admitted.update(tools)
        await handler.tool_runner.drain()
        await asyncio.gather(*tools, return_exceptions=True)
        admitted.update(handler._cp_history_tasks or ())
        admitted.update(handler._cp_cost_tasks or ())
        await type(handler)._cp_drain_history(handler)
        admitted.update(handler._cp_cost_tasks or ())
        await type(handler)._cp_drain_costs(handler)
    results.extend(await asyncio.gather(*admitted, return_exceptions=True))
    errors = [result for result in results if isinstance(result, Exception)]
    if errors:
        raise ExceptionGroup("Handler background tasks failed", errors)


async def run_native_turn(handler, pcm: bytes, tools: list[dict]) -> tuple[CascadeSession, list[dict]]:
    session = await handler.realtime.open_session(handler)
    handler.provider_ws = session
    events = []
    completed = asyncio.Event()
    errors = []

    async def consume():
        try:
            async for event in session:
                events.append(provider_event(event))
                await handler._cp_dispatch_provider_event(event)
                if event["type"] == "response.done":
                    completed.set()
        except Exception as exc:
            errors.append(exc)
            completed.set()
            raise

    pump = asyncio.create_task(consume())
    try:
        await handler.realtime.send(
            session, handler.realtime.build_session_update(handler.assistant_config, handler.system_message, tools)
        )
        if pcm:
            await handler.realtime.send_audio(session, pcm)
            await handler.realtime.send(session, {"type": "input_audio_buffer.commit"})
        handler.turn.mark_response_requested()
        await handler._cp_send_provider(session, {"type": "response.create"})
        async with asyncio.timeout(3):
            while True:
                await completed.wait()
                if errors:
                    raise ExceptionGroup("Native lifecycle dispatch failed", errors)
                reply = session.reply
                await asyncio.wait({reply.task})
                await handler._cp_await_tail()
                if session.reply is reply:
                    break
                completed.clear()
                if any(
                    event["type"] == "response.done" and event["response"]["id"] == session.reply.identity
                    for event in events
                ):
                    completed.set()
        return session, events
    finally:
        await session.close()
        pump.cancel()
        await asyncio.gather(pump, return_exceptions=True)
        await handler._cp_drain_history()
        await handler._cp_drain_costs()


def native_response_created(handler, response_id: str) -> dict:
    origin = handler._cp_reply_request_origin()
    return {
        "type": "response.created",
        "response": {
            "id": response_id,
            "origin": {"generation": origin.generation, "caller_turn": origin.caller_turn},
        },
    }


def make_openai_web_handler(**overrides) -> WebCallHandler:
    handler = make_web_handler(**overrides)
    handler.session_id = "leak-web"
    handler.state = WebCallState(session_id="leak-web")
    handler.tools = ToolClassification(frozenset({"transfer_to_assistant", "end_call"}), frozenset(), frozenset())
    handler.realtime = CascadeProvider()
    handler._control_task = None
    handler._routed_this_utterance = False
    handler.debt.remedy_attempted = False
    handler.dispatcher = ToolDispatcher(
        ctx=ToolContext(
            caller_direction=None,
            assistant_config=handler.assistant_config,
            assistant_id=uuid4(),
            session_id="leak-web",
        ),
        transcript=handler.state.messages,
    )
    handler.send_to_browser = AsyncMock(return_value=True)
    handler._handle_tool_call = AsyncMock()
    return handler
