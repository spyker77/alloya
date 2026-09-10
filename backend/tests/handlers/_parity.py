import base64
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import orjson
from sqlalchemy import select
from tests.handlers._factories import DrivenClock, make_call_handler, make_telephony_provider, make_web_handler

from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.enums.telephony import CallDirectionEnum, MessageKindEnum, SpeakerEnum
from src.handlers import call as call_module
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.messages import MessageBuilder, MessageInput
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.response_output import KB_DEAD_TURN_RECOVERY_INSTRUCTIONS, TurnVerdictEnum
from src.handlers.call_helpers.state import CallState, HangupState, TokenUsage
from src.handlers.call_helpers.tool_classification import ToolClassification
from src.handlers.call_helpers.tool_dispatch import FILE_SEARCH_TOOL_NAME
from src.handlers.web_call import WebCallState
from src.models.call import Call
from src.models.message import Message
from src.schemas.call import AssistantConfig, TeammateRef


class CallerEar:
    def __init__(self, bytes_per_ms: float) -> None:
        self._bytes_per_ms = bytes_per_ms
        self.audible_until = 0.0
        self.first_audio_at: float | None = None

    def hears(self, payload: str) -> None:
        now = time.monotonic()
        if self.first_audio_at is None:
            self.first_audio_at = now
        played_ms = len(base64.b64decode(payload)) / self._bytes_per_ms
        self.audible_until = max(now, self.audible_until) + played_ms / 1000

    def silent_for(self) -> float:
        return max(0.0, time.monotonic() - self.audible_until)

    def still_playing(self) -> bool:
        return self.audible_until > time.monotonic()


class ParityLeg:
    def __init__(self, name: str, handler) -> None:
        self.name = name
        self.h = handler
        handler._launch_control_decision = lambda _msgs: None
        self.ear = CallerEar(handler._cp_bytes_per_ms)
        if name == "web":
            browser = handler.send_to_browser

            async def _to_browser(msg, *args, **kwargs):
                if isinstance(msg, dict) and msg.get("type") == "audio":
                    self.ear.hears(msg["audio"])
                return await browser(msg, *args, **kwargs)

            handler.send_to_browser = AsyncMock(side_effect=_to_browser)
        else:
            carrier = handler.telephony.send_audio

            async def _to_carrier(ws, delta, *args, **kwargs):
                self.ear.hears(delta)
                return await carrier(ws, delta, *args, **kwargs)

            handler.telephony.send_audio = AsyncMock(side_effect=_to_carrier)

    @property
    def idle_reengaged(self) -> bool:
        return self.h._idle_reengaged

    @property
    def nudge_in_flight(self) -> bool:
        return self.h._idle_nudge_in_flight

    @property
    def caller_speaking(self) -> bool:
        return self.h._cp_caller_speaking

    def set_caller_speaking(self, v: bool) -> None:
        self.h.turn.caller_speaking = v

    @property
    def idle_seconds(self) -> float:
        return self.h.clock.elapsed_silence()

    @idle_seconds.setter
    def idle_seconds(self, v: float) -> None:
        self.h.clock.idle_for(v)

    def assistant_lines(self) -> list[str]:
        if self.name == "web":
            return [
                c.args[0]["text"]
                for c in self.h.send_to_browser.call_args_list
                if c.args
                and isinstance(c.args[0], dict)
                and c.args[0].get("type") == "transcript"
                and c.args[0].get("speaker") == "assistant"
            ]
        return [message.content for message in self.h.state.messages if message.speaker == SpeakerEnum.ASSISTANT]

    def caller_placements(self) -> list:
        if self.name == "web":
            return [m.turn for m in self.h.state.messages if m.speaker == SpeakerEnum.CALLER]
        return [
            c.args[0].turn
            for c in self.h.update_call_messages.call_args_list
            if c.args and getattr(c.args[0], "speaker", None) == SpeakerEnum.CALLER
        ]

    def caller_lines(self) -> list[str]:
        if self.name == "web":
            return [m.content for m in self.h.state.messages if m.speaker == SpeakerEnum.CALLER]
        return [
            c.args[0].content
            for c in self.h.update_call_messages.call_args_list
            if c.args and getattr(c.args[0], "speaker", None) == SpeakerEnum.CALLER
        ]

    def audio_emitted(self) -> bool:
        if self.name == "web":
            return any(
                c.args and isinstance(c.args[0], dict) and c.args[0].get("type") == "audio"
                for c in self.h.send_to_browser.call_args_list
            )
        return self.h.telephony.send_audio.await_count > 0

    def audio_bytes(self) -> bytes:
        if self.name == "web":
            payloads = [
                call.args[0]["audio"]
                for call in self.h.send_to_browser.await_args_list
                if call.args[0].get("type") == "audio"
            ]
        else:
            payloads = [call.args[1] for call in self.h.telephony.send_audio.await_args_list]
        return b"".join(base64.b64decode(payload) for payload in payloads)

    def recovery_fired(self) -> bool:
        return any(
            orjson.loads(c.args[0]).get("type") == "response.create" for c in self.h.provider_ws.send.await_args_list
        )

    def kb_recovery_fired(self) -> bool:
        return any(
            (orjson.loads(c.args[0]).get("response", {}).get("instructions") or "").startswith(
                KB_DEAD_TURN_RECOVERY_INSTRUCTIONS
            )
            for c in self.h.provider_ws.send.await_args_list
        )

    def ended(self) -> bool:  # REAL state on both legs, never a mock counter
        return self.h.state.finalized if self.name == "web" else self.h.hangup_state.requested

    async def nudge(self, elapsed: float, timeout: float) -> None:
        await self.h._maybe_idle_reengage(elapsed, timeout)

    async def farewell(self) -> None:
        await self.h._cp_speak_farewell()

    async def max_length_farewell(self) -> None:
        await self.h._cp_speak_max_length_farewell()

    async def stream_provider_audio(self, seconds: float) -> None:
        frames = int(seconds / 0.020)
        if self.name == "web":
            delta = base64.b64encode(b"\x00" * 960).decode()  # 20 ms of PCM16 @ 24 kHz
            for _ in range(frames):
                await self.h._handle_openai_message(
                    {"type": "response.output_audio.delta", "item_id": "A", "delta": delta}
                )
            return
        delta = base64.b64encode(b"\x00" * 160).decode()  # 20 ms of mulaw @ 8 kHz
        for _ in range(frames):
            await self.h._handle_audio_delta_event({"item_id": "A", "delta": delta})

    def queued_playback(self) -> int:
        return self.h.state.marks_pending if self.name == "telephony" else 0

    def vad_armed(self) -> bool:
        return self.h._cp_enable_caller_vad.await_count > 0

    def arm_vad_watcher(self) -> None:
        self.h._cp_enable_caller_vad = AsyncMock()

    def fail_mid_response(self) -> None:
        self.h._cp_record_response_usage = AsyncMock(side_effect=RuntimeError("pricing sink down"))

    def carrier_still_playing(self, frames: int) -> None:
        if self.name == "telephony":  # web has no mark queue — its drain reads the playback clock
            self.h.state.marks_pending = frames

    async def drain_playback(self) -> None:
        if self.name == "web":
            await self.h._drain_assistant_audio()
        else:
            await self.h.lifecycle_manager.drain_playback()

    def discarded_playback(self) -> bool:  # web tells the browser to drop its queue; telephony clears the carrier
        if self.name == "web":
            return any(
                c.args and isinstance(c.args[0], dict) and c.args[0].get("type") == "stop_playback"
                for c in self.h.send_to_browser.call_args_list
            )
        return self.h.telephony.send_clear.await_count > 0

    def playback_cut(self) -> bool:
        if self.name == "web":
            return any(
                c.args
                and isinstance(c.args[0], dict)
                and (
                    c.args[0].get("type") == "stop_playback"
                    or (c.args[0].get("type") == "user_speaking" and c.args[0].get("speaking") is True)
                )
                for c in self.h.send_to_browser.call_args_list
            )
        return self.h.telephony.send_clear.await_count > 0

    def truncate_sent(self) -> bool:
        return any(
            orjson.loads(c.args[0]).get("type") == "conversation.item.truncate"
            for c in self.h.provider_ws.send.await_args_list
            if c.args
        )

    async def caller_says(self, text: str) -> None:
        if self.name == "web":
            await self.h._handle_openai_message(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": text,
                }
            )
        else:
            await self.h._handle_transcription({"transcript": text})

    async def caller_starts_speaking(self) -> None:
        if self.name == "web":
            await self.h._handle_openai_message({"type": "input_audio_buffer.speech_started"})
        else:
            await self.h._handle_speech_started_event({})

    async def caller_stops_speaking(self) -> None:
        if self.name == "web":
            await self.h._handle_openai_message({"type": "input_audio_buffer.speech_stopped"})
        else:
            await self.h._handle_speech_stopped_event({})

    async def echo_barrage(self, text: str) -> None:
        if self.name == "web":
            await self.h._handle_openai_message({"type": "input_audio_buffer.speech_started"})
            await self.h._handle_openai_message({"type": "input_audio_buffer.speech_stopped"})
            await self.h._handle_openai_message(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": text,
                }
            )
        else:
            await self.h._handle_speech_started_event({})
            await self.h._handle_speech_stopped_event({})
            await self.h._handle_transcription({"transcript": text})

    def speaking_toggles(self) -> list:  # web-only: user_speaking events pushed to the browser
        if self.name != "web":
            return []
        return [
            c.args[0]
            for c in self.h.send_to_browser.call_args_list
            if c.args and isinstance(c.args[0], dict) and c.args[0].get("type") == "user_speaking"
        ]

    def offer_kb_tool(self) -> None:
        kb = ToolClassification(frozenset({FILE_SEARCH_TOOL_NAME}), frozenset(), frozenset())
        if self.name == "web":
            self.h.tools = kb
        else:
            self.h.tools_executor.tools = kb

    async def response_done(self, output_items: list[dict], *, heard: bool) -> None:
        self.h.turn.audio_forwarded = heard
        if self.name == "web":
            await self.h._handle_response_done({"response": {"output": output_items}})
        else:
            await self.h.handle_response_done({"response": {"output": output_items}})
        await self.h._cp_await_tail()

    async def recoverable_error(self, *, file_search_attempted: bool) -> bool:
        self.h.turn.leak_guard.file_search_narrated = file_search_attempted
        return await self.h._recover_if_recoverable_error({"message": "INVALID_ARGUMENT: Empty text"})

    async def provider_error(self) -> None:
        payload = {"type": "error", "error": {"code": "INTERNAL", "message": "boom"}}
        if self.name == "web":
            await self.h._handle_openai_message(payload)
        else:
            await self.h._handle_provider_error_event(payload)

    async def apply_end(self) -> None:  # the control plane classified the caller's goodbye as END
        await self.h._apply_end_decision()

    def set_ending(self) -> None:  # the call is mid-END drain (web) / hangup requested (telephony)
        if self.name == "web":
            self.h.state.ending = True
        else:
            self.h.hangup_state.requested = True

    def reconnect_sent(self) -> list[dict]:  # everything the fresh socket received during the reconnect
        return [orjson.loads(c.args[0]) for c in self.h.provider_ws.send.await_args_list]


def _wire_reconnect(leg: ParityLeg) -> ParityLeg:
    h = leg.h
    h.realtime.connection_params = lambda _m: ("ws://fake", {})
    h._cp_play_reengagement = AsyncMock()  # bridge covered by dedicated tests; here we verify config-on-wire
    if leg.name == "web":
        h.dispatcher = SimpleNamespace(build_tools=AsyncMock(return_value=[]), generation=0)
    else:
        h.tools_executor = SimpleNamespace(
            build_tools_list=AsyncMock(return_value=[]),
            generation=0,
            dispatcher=SimpleNamespace(vector_store_id=None, read_tool_defs=[]),
        )
    return leg


def _web_leg() -> ParityLeg:
    h = make_web_handler()
    h.session_id = "parity-web"
    h.state = WebCallState(session_id="parity-web")
    h.state.waiting_for_initial_greeting = False
    h.tools = ToolClassification(frozenset({"end_call"}), frozenset(), frozenset())
    h.realtime = OpenAIRealtimeProvider()
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h._cp_remedy_attempted = False
    h.assistant_config = SimpleNamespace(
        forward_phone_number=None,
        teammates=[],
        specialty=None,
        workspace_id=None,
        name="Parity",
        description=None,
        voice=YandexVoiceEnum.MARINA,
        amplua=YandexAmpluaEnum.NEUTRAL,
    )
    h.provider_ws = AsyncMock()
    h.provider_ws.state.name = "OPEN"
    h.send_to_browser = AsyncMock()
    h._handle_tool_call = AsyncMock()
    h._force_end = AsyncMock()
    return ParityLeg("web", h)


def _telephony_leg() -> ParityLeg:
    h = make_call_handler()
    h.call_id = "parity-tel"
    h.turn.discarded_item_id = None
    h.state = CallState()
    h.state.latest_media_timestamp = 1000
    h.hangup_state = HangupState()
    h.tokens = TokenUsage()
    h.realtime = YandexRealtimeProvider()
    h.recorder = None
    h.live_manager = None
    h.pcm_mirror_warned = set()
    h.call = Call(
        id="call-1",
        workspace_id=None,
        currency="RUB",
        direction=CallDirectionEnum.INCOMING,
        outgoing_number="+79990001122",  # inbound: the caller
        called_number="+70000000001",
    )
    h.assistant_config = SimpleNamespace(
        forward_phone_number=None,
        teammates=[],
        specialty=None,
        name="Parity",
        workspace_id=h.call.workspace_id,
        description=None,
        voice=YandexVoiceEnum.MARINA,
        amplua=YandexAmpluaEnum.NEUTRAL,
    )
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h._cp_remedy_attempted = False
    h.websocket = AsyncMock()
    h.provider_ws = AsyncMock()
    h.provider_ws.state.name = "OPEN"
    h.telephony = make_telephony_provider()

    async def _append(msg):  # the real one appends to state.messages; a bare mock hides pending-question loss
        h.state.messages.append(msg)

    h.update_call_messages = AsyncMock(side_effect=_append)

    async def _append_response(message, origin):
        if origin is not None and origin.history_sequence is not None:
            h.state.messages[origin.history_sequence] = message
        else:
            await h.update_call_messages(message)
            if origin is not None:
                origin.history_sequence = len(h.state.messages) - 1
        if origin is not None:
            origin.history = message

    h._cp_commit_response_history = AsyncMock(side_effect=_append_response)
    h.finalize_call_once = AsyncMock()  # real body does DB + billing + recording; the only true seam here
    h.tools_executor = SimpleNamespace(
        tools=ToolClassification(frozenset({"end_call"}), frozenset(), frozenset()),
        generation=0,
        dispatcher=SimpleNamespace(vector_store_id=None, read_tool_defs=[]),
    )
    h.update_token_usage = AsyncMock()
    h.openai_dispatcher = OpenAIEventDispatcher()
    h._setup_event_handlers()
    return ParityLeg("telephony", h)


LEGS = [_web_leg, _telephony_leg]


LEG_IDS = ["web", "telephony"]


def _attach_kb(leg: ParityLeg) -> ParityLeg:
    store = SimpleNamespace(vector_store_id="vs-parity", generation=0, read_tool_defs=[])
    leg.h.assistant_config.workspace_id = None
    if leg.name == "web":
        leg.h.tools = ToolClassification(frozenset({"file_search"}), frozenset(), frozenset())
        leg.h.dispatcher = store
    else:
        leg.h.tools_executor = SimpleNamespace(
            tools=ToolClassification(frozenset({"file_search"}), frozenset(), frozenset()),
            dispatcher=store,
            generation=0,
        )
    leg.h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="сколько стоит минута")]
    return leg


WORKSPACE = uuid4()


TEAM = uuid4()


FOREIGN_TEAM = uuid4()


A_ID, B_ID, C_ID, D_ID = uuid4(), uuid4(), uuid4(), uuid4()


BOOK = "yclients_book_appointment"


def _cfg(name: str, assistant_id, team_id, teammates=()) -> AssistantConfig:
    return AssistantConfig(
        workspace_id=WORKSPACE,
        assistant_id=assistant_id,
        team_id=team_id,
        name=name,
        system_prompt=f"Ты — {name}.",
        raw_system_prompt=f"Ты — {name}.",
        voice=YandexVoiceEnum.MARINA,
        teammates=list(teammates),
    )


B_REF = TeammateRef(assistant_id=B_ID, name="Техподдержка", description="технические вопросы")


C_REF = TeammateRef(assistant_id=C_ID, name="Чужой", description="из другой команды")


D_REF = TeammateRef(assistant_id=D_ID, name="Продажи", description="тарифы и оплата")


COORDINATOR = _cfg("Координатор", A_ID, TEAM, teammates=[B_REF, D_REF])


SPECIALIST = _cfg("Техподдержка", B_ID, TEAM, teammates=[D_REF])  # same team → routable, can route onward


SALES = _cfg("Продажи", D_ID, TEAM)  # a THIRD same-team specialist, for multi-hop chains


FOREIGN = _cfg("Чужой", C_ID, FOREIGN_TEAM)  # different team → must be rejected


class TeamLeg:
    def __init__(self, name: str, handler) -> None:
        self.name = name
        self.h = handler

    @property
    def active_name(self) -> str:
        return self.h.assistant_config.name

    @property
    def dispatcher(self):
        return self.h.dispatcher if self.name == "web" else self.h.tools_executor._ensure_dispatcher()

    @property
    def transfer_count(self) -> int:
        return self.h.transfer_count

    def reengagement_lines(self) -> list[str]:
        return [c.args[0] for c in self.h._cp_play_reengagement.call_args_list if c.args]

    @property
    def routed_this_utterance(self) -> bool:
        return self.h._routed_this_utterance

    @property
    def ended(self) -> bool:
        return self.h.state.finalized

    def set_caller_speaking(self, v: bool) -> None:
        self.h.turn.caller_speaking = v

    def message_count(self) -> int:
        return len(self.h.state.messages)

    def handoff_announced(self) -> bool:
        if self.name == "web":  # web pushes a {"type":"handoff"} event to the browser UI
            return any(
                c.args and isinstance(c.args[0], dict) and c.args[0].get("type") == "handoff"
                for c in self.h.send_to_browser.call_args_list
            )
        return any(  # telephony records a tagged handoff line in the transcript
            c.args and getattr(c.args[0], "kind", None) == MessageKindEnum.HANDOFF
            for c in self.h.update_call_messages.call_args_list
        )

    def reply_driven(self) -> bool:  # the post-swap response.create that makes the new assistant answer
        return any(
            c.args and orjson.loads(c.args[0]).get("type") == "response.create"
            for c in self.h.provider_ws.send.call_args_list
        )

    def session_updates(self) -> list[dict]:
        sent = [orjson.loads(c.args[0]) for c in self.h.provider_ws.send.call_args_list if c.args]
        return [p for p in sent if p.get("type") == "session.update"]

    def forced_steering(self) -> list[dict]:  # response.create carrying a tool_choice / instructions override
        sent = [orjson.loads(c.args[0]) for c in self.h.provider_ws.send.call_args_list if c.args]
        return [p for p in sent if p.get("type") == "response.create" and p.get("response")]

    async def dead_turn(self) -> None:  # a response.done that produced nothing, with no control decision pending
        await self.h._cp_apply_control_tail(False, False, None, TurnVerdictEnum.EMPTY, "", None)

    async def provider_audio_reaches_caller(self) -> None:
        await self.h._cp_dispatch_provider_event(
            orjson.dumps(
                {
                    "type": "response.created",
                    "response": {"id": "resp_debt_1"},
                }
            ).decode()
        )
        delta = base64.b64encode(b"\x00" * 640).decode()
        await self.h._cp_dispatch_provider_event(
            orjson.dumps(
                {
                    "type": "response.output_audio.delta",
                    "delta": delta,
                    "item_id": "i1",
                    "response_id": "resp_debt_1",
                }
            ).decode()
        )

    def spy_on_vad(self) -> AsyncMock:
        spy = AsyncMock()
        self.h._cp_enable_caller_vad = spy
        return spy

    async def caller_barges_in(self) -> None:
        self.h.turn.account_audio_out("resp-item", base64.b64encode(bytes(480)).decode())
        if self.name == "telephony":
            self.h.state.response_start_timestamp = 0
            self.h.state.latest_media_timestamp = 1200
            self.h.telephony.send_clear = AsyncMock(return_value=True)
            await self.h.handle_speech_started_event()
        else:
            for _ in self.h.turn.on_speech_started():
                pass

    def spy_on_real_drain(self, calls: list) -> None:
        drain = AsyncMock(side_effect=lambda: calls.append("drain"))
        if self.name == "telephony":
            self.h.lifecycle_manager.drain_playback = drain
        else:
            self.h._drain_assistant_audio = drain

    async def spawn_tool_call(self, generation: int) -> None:
        await self.h.tool_runner.spawn({"name": BOOK, "call_id": "c1", "arguments": "{}"}, generation)
        await self.h.tool_runner.drain()

    def stub_tool_execution(self) -> None:
        self.dispatcher.execute_integration_tool = AsyncMock(return_value=None)
        self.dispatcher.execute_mcp_tool = AsyncMock(return_value=None)

    async def route(self, teammate: TeammateRef) -> None:  # the control plane classified the turn as ROUTE
        await self.h._apply_route(teammate)

    @property
    def reply_pending(self) -> bool:  # the specialist reply is deferred, awaiting the swap's session.updated ack
        return self.h._pending_post_swap_reply

    async def session_updated(self) -> None:  # the provider confirms the swap's session.update was applied
        if self.name == "telephony":
            await self.h._handle_session_debug_event({"type": "session.updated"})
        else:
            await self.h._handle_openai_message({"type": "session.updated"})

    def seed_history(self) -> None:  # a caller question + the coordinator's reply already in the transcript
        self.h.state.messages.append(MessageBuilder.caller_message("хочу узнать про скидку на годовой тариф"))
        self.h.state.messages.append(MessageBuilder.assistant_message("секунду, подключаю специалиста"))


def _team_telephony_leg(**overrides) -> TeamLeg:
    h = make_call_handler(call_id="team-tel", assistant_config=COORDINATOR, active_assistant_id=A_ID, **overrides)
    h.state.latest_media_timestamp = 1000
    h.live_manager = None
    h.transfer_count = 0
    h.call = SimpleNamespace(
        id=uuid4(),
        workspace_id=WORKSPACE,
        currency="RUB",
        call_variables=None,
        parent_call_id=None,
        assistant_id=A_ID,
        assistant_config={"name": "Координатор"},
        started_at=None,
        assistant_config_history=None,
        direction=CallDirectionEnum.INCOMING,
        called_number="+79990000000",
        outgoing_number="+74950000000",
    )
    h.update_call_messages = AsyncMock()
    h.lifecycle_manager.drain_playback = AsyncMock()
    h._cp_play_reengagement = AsyncMock()
    return TeamLeg("telephony", h)


def _team_web_leg(**overrides) -> TeamLeg:
    h = make_web_handler(session_id="team-web", assistant_config=COORDINATOR, assistant_id=A_ID, **overrides)
    h.realtime = OpenAIRealtimeProvider()
    h.transfer_count = 0
    h._cp_play_reengagement = AsyncMock()
    return TeamLeg("web", h)


TEAM_LEGS = [_team_web_leg, _team_telephony_leg]


TEAM_LEG_IDS = ["web", "telephony"]


async def _lifecycle_leg(make_leg, create_call, monkeypatch):
    clock = DrivenClock()
    clock.advance(2)
    leg = make_leg(clock=clock)
    h = leg.h
    h.realtime = YandexRealtimeProvider()
    h.assistant_config = h.assistant_config.model_copy(update={"teammates": []})
    h._cp_provider_vad_forced = True
    h._cp_spawn_control_tail = Mock()
    h._cp_spawn_tool_call = AsyncMock()
    if leg.name == "telephony":
        h.call = await create_call()
        h.update_call_messages = CallWebSocketHandler.update_call_messages.__get__(h)
        h.recorder = SimpleNamespace(get_offset_ms=lambda: int(h.clock.now() * 1000))
        h._mirror_pcm = AsyncMock()
        monkeypatch.setattr("src.handlers.call.publish_workspace_event", AsyncMock())
    return leg


async def _assert_lifecycle_history(leg, db_session, expected):
    actual = [(m.content, m.audio_offset_ms, m.citations) for m in leg.h.state.messages]
    assert actual == expected
    if leg.name == "telephony":
        rows = (
            await db_session.execute(
                select(Message.content, Message.audio_offset_ms, Message.citations)
                .where(Message.call_id == leg.h.call.id)
                .order_by(Message.sequence)
            )
        ).all()
        assert [tuple(row) for row in rows] == expected
        frames = [
            {"sequence": c.args[1].message.sequence, "text": c.args[1].message.message}
            for c in call_module.publish_workspace_event.call_args_list
            if hasattr(c.args[1], "message")
        ]
    else:
        frames = [c.args[0] for c in leg.h.send_to_browser.call_args_list if c.args[0].get("type") == "transcript"]
    projected = {f["sequence"]: f["text"] for f in frames}
    assert [projected[sequence] for sequence in sorted(projected)] == [row[0] for row in expected]
