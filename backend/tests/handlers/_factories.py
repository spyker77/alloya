import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from src.config import CONFIG
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.caller_vad import CallerVoiceProbe
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.dtmf import CallDTMFHandler
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.latency import CallLatencyObserver
from src.handlers.call_helpers.lifecycle import CallLifecycleManager
from src.handlers.call_helpers.realtime_provider import YandexRealtimeProvider, get_realtime_provider
from src.handlers.call_helpers.state import (
    CallState,
    HangupState,
    TaskState,
    TokenUsage,
    TurnLatencyTracker,
)
from src.handlers.call_helpers.telephony.base import TelephonyProvider
from src.handlers.call_helpers.tool_classification import NO_TOOLS
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tool_runner import ToolCallRunner
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.handlers.web_call import WebCallHandler, WebCallState


def make_telephony_provider() -> MagicMock:
    """Build one contract-complete transport fake for handler tests.

    Keeping this aligned with ``TelephonyProvider`` prevents a new carrier control
    message from turning every handler fixture into a subtly different transport.
    """
    provider = MagicMock(spec=TelephonyProvider)
    provider.stream_id = "MZ_test"
    provider.frames_received = 0
    provider.send_audio = AsyncMock(return_value=True)
    provider.send_mark = AsyncMock(return_value=True)
    provider.send_clear = AsyncMock(return_value=True)
    provider.send_reset_vad = AsyncMock(return_value=True)
    provider.send_dtmf = AsyncMock(return_value=True)
    return provider


class DrivenClock(ConversationClock):
    """A conversation clock tests drive by hand: now() is a dial, wait() advances it and yields once.

    Replaces the global asyncio.sleep/time.monotonic monkeypatch, which did not fake one wait — it
    disabled every timeout, backoff and playout clock in the code under test at once, including the
    pacing that two real production incidents lived in.
    """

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
    handler.call_id = "test-call"
    handler.call = SimpleNamespace(
        id=uuid4(),
        workspace_id=None,
        call_variables=None,
        assistant_id=uuid4(),
        parent_call_id=None,
    )
    handler.websocket = AsyncMock()
    handler.assistant_config = SimpleNamespace(
        teammates=[],
        forward_phone_number=None,
        name="Тест",
        specialty=None,
        voice="marina",
        workspace_id=None,
    )
    handler.telephony = make_telephony_provider()
    handler.telephony_control = AsyncMock()
    handler.live_manager = AsyncMock()
    handler.system_message = ""
    handler.state = CallState()
    handler.hangup_state = HangupState()
    handler.tasks = TaskState()
    handler.tokens = TokenUsage()
    handler.realtime = YandexRealtimeProvider()
    handler.active_assistant_id = handler.call.assistant_id
    handler.clock = overrides.pop("clock", ConversationClock())
    handler.turn = TurnEngine(handler.clock.now)
    handler.tools_executor = CallToolsExecutor(handler)
    handler.tool_runner = ToolCallRunner(
        lambda call: handler.handle_tool_call(call),
        "Call test-call",
        lambda: handler.tools_executor.generation,
    )
    handler.lifecycle_manager = CallLifecycleManager(handler)
    handler.dtmf_handler = CallDTMFHandler(handler)
    handler._cp_init_caller_turns()
    handler.call_session = None
    handler.pcm_mirror_warned = set()
    handler.handover_transcriber = None
    handler.handover_offsets = {}
    handler.openai_dispatcher = OpenAIEventDispatcher()
    handler._setup_event_handlers()
    handler.recorder = None
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    for name, value in overrides.items():
        setattr(handler, name, value)
    return handler


def make_web_handler(**overrides) -> WebCallHandler:
    session_id = overrides.get("session_id", "test-web")
    handler = object.__new__(WebCallHandler)
    handler.session_id = session_id
    handler.state = WebCallState(session_id=session_id)
    handler.assistant_config = SimpleNamespace(
        teammates=[],
        system_prompt="",
        name="Тест",
        specialty=None,
        voice="marina",
        workspace_id=None,
    )
    handler.assistant_id = uuid4()
    handler.websocket = AsyncMock()
    handler.user_id = uuid4()
    handler.system_message = handler.assistant_config.system_prompt
    handler.tools = NO_TOOLS
    handler.realtime = get_realtime_provider(CONFIG.REALTIME_MODEL)
    handler.clock = overrides.pop("clock", ConversationClock())
    handler.turn = TurnEngine(handler.clock.now)
    handler._cp_init_caller_turns()
    handler.voice_probe = CallerVoiceProbe()
    handler.turn_latency = TurnLatencyTracker()
    handler._latency_observer = CallLatencyObserver(handler.turn_latency, call_id=session_id)
    handler.tool_runner = ToolCallRunner(
        lambda call: handler._handle_tool_call(call),
        f"Web call {session_id}",
        lambda: handler.dispatcher.generation,
    )
    handler.dispatcher = ToolDispatcher(
        ctx=ToolContext(
            assistant_config=handler.assistant_config,
            assistant_id=handler.assistant_id,
            session_id=session_id,
            test_mode=True,
        ),
        transcript=handler.state.messages,
    )
    handler.provider_ws = AsyncMock()
    handler.provider_ws.state.name = "OPEN"
    handler.send_to_browser = AsyncMock()
    for name, value in overrides.items():
        setattr(handler, name, value)
    return handler


def make_mock_websocket() -> MagicMock:
    ws = MagicMock()
    ws.send_text = AsyncMock()
    ws.close = AsyncMock()
    return ws
