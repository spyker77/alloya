import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import orjson
import pytest

from src.ai.agents.callback_extract_agent import ExtractedCallback
from src.ai.agents.control_agent import ControlAction, SideActionEnum
from src.ai.agents.email_compose_agent import ComposedEmail
from src.ai.agents.message_extract_agent import CapturedMessage
from src.ai.control import ControlOutcome
from src.enums.assistant import YandexAmpluaEnum, YandexVoiceEnum
from src.enums.billing import CostCategoryEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.constants import MAX_TRANSFERS_PER_CALL
from src.handlers.call_helpers.control_plane import (
    CALLBACK_SCHEDULED_LINE,
    CALLBACK_UNAVAILABLE_LINE,
    EMAIL_FILLER_LINE,
    EMAIL_SENT_LINE,
    EMAIL_UNAVAILABLE_LINE,
    GOODBYE_LINE,
    IDLE_FAREWELL_LINE,
    IDLE_REENGAGE_LINE,
    KB_FILLER_LINE,
    TAKE_MESSAGE_SENT_LINE,
    TAKE_MESSAGE_UNAVAILABLE_LINE,
)
from src.handlers.call_helpers.events import OpenAIEventDispatcher
from src.handlers.call_helpers.knowledge_retrieval import KbRetrieval
from src.handlers.call_helpers.messages import MessageInput
from src.handlers.call_helpers.provider import GREETING_INSTRUCTION_PREFIX
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.session import CallSessionManager
from src.handlers.call_helpers.state import CallState, HangupState, TokenUsage
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.handlers.web_call import WebCallHandler, WebCallState
from src.schemas.call import TeammateRef


@pytest.fixture(autouse=True)
def _fake_synth(monkeypatch):
    async def _synth(text, voice, role, sample_rate=None):
        return b"\x00\x00" * 240  # deterministic PCM — the play path runs for real, only the network TTS is faked

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_speech", _synth)


class ParityLeg:
    """A real call handler + a uniform probe over its caller-facing sinks, so one spec reads identically on both."""

    def __init__(self, name: str, handler) -> None:
        self.name = name
        self.h = handler
        handler._launch_control_decision = lambda _msgs: None  # no real LLM control decision in a unit parity test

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
        if self.name == "telephony":
            self.h.state.speech.user_speaking = v
        else:
            self.h.turn.caller_speaking = v

    @property
    def activity(self) -> float:
        s = self.h.state
        return s.speech.last_activity_monotonic if hasattr(s, "speech") else s.last_activity_monotonic

    @activity.setter
    def activity(self, v: float) -> None:
        s = self.h.state
        if hasattr(s, "speech"):
            s.speech.last_activity_monotonic = v
        else:
            s.last_activity_monotonic = v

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
        return [
            c.args[0].content
            for c in self.h.update_call_messages.call_args_list
            if c.args and getattr(c.args[0], "speaker", None) == SpeakerEnum.ASSISTANT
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

    def recovery_fired(self) -> bool:
        return self.h.provider_ws.send.await_count > 0  # _maybe_recover_dead_turn re-prompts via provider_ws.send

    def ended(self) -> bool:  # web hangs up via _end_browser_call (→ finalized); telephony via request_hangup
        return self.h.state.finalized if self.name == "web" else self.h.request_hangup.await_count > 0

    async def nudge(self, elapsed: float, timeout: float) -> None:
        await self.h._maybe_idle_reengage(elapsed, timeout)

    async def farewell(self) -> None:
        await self.h._cp_speak_farewell()

    async def echo_barrage(self, text: str) -> None:
        # The assistant's own injected audio echoing back through the caller leg (mic / carrier).
        if self.name == "web":
            await self.h._handle_openai_message({"type": "input_audio_buffer.speech_started"})
            await self.h._handle_openai_message({"type": "input_audio_buffer.speech_stopped"})
            await self.h._handle_openai_message(
                {"type": "conversation.item.input_audio_transcription.completed", "transcript": text}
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

    async def response_done(self, output_items: list[dict], *, heard: bool) -> None:
        self.h.turn.audio_forwarded = heard
        if self.name == "web":
            await self.h._handle_response_done({"response": {"output": output_items}})
        else:
            await self.h.handle_response_done({"response": {"output": output_items}})

    async def recoverable_error(self, *, file_search_attempted: bool) -> bool:
        self.h.turn.leak_guard.file_search_narrated = file_search_attempted
        return await self.h._recover_if_recoverable_error({"message": "INVALID_ARGUMENT: Empty text"})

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
    h.assistant_config.llm_model = "m"
    h.realtime.connection_params = lambda _m: ("ws://fake", {})
    h._cp_play_reengagement = AsyncMock()  # bridge covered by dedicated tests; here we verify config-on-wire
    if leg.name == "web":
        h.dispatcher = SimpleNamespace(build_tools=AsyncMock(return_value=[]))
    else:
        h.tools_executor = SimpleNamespace(build_tools_list=AsyncMock(return_value=[]))
        h.session_manager = CallSessionManager(h)
    return leg


def _web_leg() -> ParityLeg:
    h = object.__new__(WebCallHandler)
    h.session_id = "parity-web"
    h.state = WebCallState(session_id="parity-web")
    h.state.waiting_for_initial_greeting = False
    h.tool_names = frozenset({"end_call"})
    h.realtime = OpenAIRealtimeProvider()
    h.turn = TurnEngine()
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h._dead_turn_recovered = False
    h.assistant_config = SimpleNamespace(
        teammates=[],
        workspace_id=None,
        name="Parity",
        description=None,
        voice=YandexVoiceEnum.MARINA,
        amplua=YandexAmpluaEnum.NEUTRAL,
    )
    h.provider_ws = AsyncMock()
    h.send_to_browser = AsyncMock()
    h._handle_tool_call = AsyncMock()
    h._force_end = AsyncMock()
    return ParityLeg("web", h)


def _telephony_leg() -> ParityLeg:
    h = object.__new__(CallWebSocketHandler)
    h.call_id = "parity-tel"
    h.turn = TurnEngine()
    h.turn.discarded_item_id = None
    h.state = CallState()
    h.state.latest_media_timestamp = 1000
    h.hangup_state = HangupState()
    h.tokens = TokenUsage()
    h.realtime = YandexRealtimeProvider()
    h.recorder = None
    h.live_manager = None
    h._pcm_mirror_warned = set()
    h.call = SimpleNamespace(id="call-1", workspace_id=None, currency="RUB")
    h.assistant_config = SimpleNamespace(
        teammates=[],
        name="Parity",
        description=None,
        voice=YandexVoiceEnum.MARINA,
        amplua=YandexAmpluaEnum.NEUTRAL,
    )
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h._dead_turn_recovered = False
    h.websocket = AsyncMock()
    h.provider_ws = AsyncMock()
    h.telephony = SimpleNamespace(
        stream_id="MZ_test",
        send_audio=AsyncMock(return_value=True),
        send_clear=AsyncMock(),
        send_mark=AsyncMock(return_value=True),
    )
    h.update_call_messages = AsyncMock()
    h.finalize_call_once = AsyncMock()
    h.request_hangup = AsyncMock()
    h.send_mark = AsyncMock()
    h.tools_executor = SimpleNamespace(tool_names=frozenset({"end_call"}))
    h.update_token_usage = AsyncMock()
    h.openai_dispatcher = OpenAIEventDispatcher()
    h._setup_event_handlers()
    return ParityLeg("telephony", h)


LEGS = [_web_leg, _telephony_leg]
LEG_IDS = ["web", "telephony"]


# 1. idle: single check-in → spoken goodbye, identical on both legs
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_idle_checkin_then_farewell(make_leg):
    leg = make_leg()

    await leg.nudge(19, 30)  # below timeout-LEAD (20) → no check-in yet
    await leg.nudge(20, 30)  # elapsed >= timeout-LEAD (20) → the one check-in
    await leg.farewell()

    assert leg.assistant_lines() == [IDLE_REENGAGE_LINE, IDLE_FAREWELL_LINE]
    assert leg.audio_emitted() is True  # the real _cp_play_pcm ran on this leg
    assert leg.nudge_in_flight is False  # echo guard cleared after each injected clip


# 2. echo guard: the assistant's own injected audio echoing back must change NOTHING
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_own_echo_is_ignored(make_leg):
    leg = make_leg()
    leg.activity = 100.0
    leg.h._idle_reengaged = True
    leg.h._cp_self_speech = IDLE_REENGAGE_LINE  # our nudge/goodbye is playing

    await leg.echo_barrage("вы всё ещё на связи")  # speech_started/stopped + a transcript of our own words

    assert leg.activity == 100.0  # silence clock NOT reset → the hangup still progresses
    assert leg.idle_reengaged is True  # check-in NOT re-armed
    assert leg.caller_speaking is False  # echo did not flip the speaking latch
    assert leg.assistant_lines() == []  # echo NOT committed as anyone's turn
    assert leg.speaking_toggles() == []  # (web) no spurious user_speaking event pushed during self-speech


# 2b. ...but a REAL caller talking over our nudge must still be recorded. The caller's audio reaches the provider
# regardless, so the model hears and ANSWERS this turn; a time-window guard dropped it and left an assistant reply
# with no question above it (founder-reported). The guard must key on CONTENT, which is why both legs get both tests.
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_genuine_turn_over_the_nudge_is_kept(make_leg):
    leg = make_leg()
    leg.h._cp_self_speech = IDLE_REENGAGE_LINE  # our nudge is playing

    await leg.echo_barrage("да, запишите меня на завтра")  # not our words — a real caller talking over us

    assert leg.caller_lines() == ["да, запишите меня на завтра"]


# 3. commit only what was HEARD; an unheard turn recovers instead of showing shown-not-spoken text
_TEXT_TURN = [{"content": [{"type": "output_audio", "transcript": "Чем могу помочь?"}]}]


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_heard_turn_is_committed(make_leg):
    leg = make_leg()

    await leg.response_done(_TEXT_TURN, heard=True)

    assert leg.assistant_lines() == ["Чем могу помочь?"]  # heard → shown
    assert leg.recovery_fired() is False  # a real answer landed → no dead-turn re-prompt


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_unheard_turn_is_not_committed_and_recovers(make_leg):
    leg = make_leg()

    await leg.response_done(_TEXT_TURN, heard=False)  # produced text but no audio reached the caller

    assert leg.assistant_lines() == []  # never show what wasn't spoken (the "Минутку…" shown-not-spoken bug)
    assert leg.recovery_fired() is True  # falls through to a silent dead-turn re-prompt, not dead air


# 4. a clear goodbye ENDS the call: one clean spoken goodbye, then hangup — identical on both legs
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_clear_goodbye_ends_the_call(make_leg):
    leg = make_leg()
    leg.h.state.last_response_heard = False  # the model's own closing turn wasn't heard clean

    await leg.apply_end()  # the classifier decided the caller is ending the call

    assert leg.ended() is True  # it actually hangs up — no confirm/instruction limbo that never resolves
    assert leg.assistant_lines() == [GOODBYE_LINE]  # exactly one clean, injected goodbye (no leaked tag, no double)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_goodbye_not_repeated_when_model_already_said_it(make_leg):
    leg = make_leg()
    leg.h.state.last_response_heard = True  # the model already spoke a clean goodbye the caller heard

    await leg.apply_end()

    assert leg.ended() is True
    assert leg.assistant_lines() == []  # no second injected goodbye → no double


# 5. the extracted response.done control tail resolves a pending decision and applies it — identical on both legs
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_response_done_resolves_and_applies_pending_control(make_leg):
    leg = make_leg()

    async def _decided():
        return ControlOutcome(ControlAction.END, None, None)  # the classifier decided the caller is ending the call

    leg.h._control_task = asyncio.ensure_future(_decided())
    await leg.response_done(_TEXT_TURN, heard=True)  # a heard closing turn + a pending END, resolved in the tail

    assert leg.assistant_lines() == ["Чем могу помочь?"]  # the heard turn committed
    assert leg.ended() is True  # ...and the pending END resolved + applied through _cp_apply_control_tail


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_end_deferred_while_caller_speaking(make_leg):
    leg = make_leg()
    leg.set_caller_speaking(True)
    leg.h.state.last_response_heard = False

    await leg.apply_end()

    assert leg.ended() is False  # never cut off / talk over a mid-utterance caller
    assert leg.assistant_lines() == []  # no goodbye played over them


# 6. a failed synth leaves NO phantom transcript line (the line the caller never heard)
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_no_phantom_line_when_synth_fails(make_leg, monkeypatch):
    async def _boom(text, voice, role, sample_rate=None):
        raise RuntimeError("speechkit unavailable")

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.synthesize_speech", _boom)  # overrides _fake_synth
    leg = make_leg()

    await leg.nudge(20, 30)  # the check-in wants to fire, but synth raises

    assert leg.assistant_lines() == []  # nothing spoken → nothing recorded
    assert leg.audio_emitted() is False


# 7. mid-END (drain/hangup), a concurrent silence-timeout farewell must NOT double-goodbye — both legs
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_ending_blocks_concurrent_silence_farewell(make_leg):
    leg = make_leg()
    leg.set_ending()  # web: mid-drain (_ending); telephony: hangup requested — both must read _cp_ending True

    await leg.farewell()  # a silence tick fires the farewell at the same moment

    assert leg.assistant_lines() == []  # _cp_ending guard blocks it → no second goodbye over the END one


# 8. a resolved control action (ROUTE) on an unheard turn SUPPRESSES dead-turn recovery (control_acted threading)
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_control_acted_suppresses_dead_turn_recovery(make_leg):
    leg = make_leg()
    leg.h._apply_control_decision = AsyncMock()  # verify the tail's control_acted threading, not the real swap

    async def _decided():
        return ControlOutcome(
            ControlAction.ROUTE, TeammateRef(assistant_id=uuid4(), name="Tech", description="d"), None
        )

    leg.h._control_task = asyncio.ensure_future(_decided())
    await leg.response_done(_TEXT_TURN, heard=False)  # unheard turn — would normally dead-turn-recover

    leg.h._apply_control_decision.assert_awaited_once()  # the ROUTE was applied
    assert leg.recovery_fired() is False  # ...and control_acted suppressed the re-prompt (no dead-air double-drive)


# 9. a mid-call reconnect resumes WITHOUT re-greeting, config really on the fresh socket — identical on both legs
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_reconnect_resumes_with_real_config_on_wire(make_leg, monkeypatch):
    leg = _wire_reconnect(make_leg())
    leg.h.system_message = "BASE PROMPT"
    leg.h.state.waiting_for_initial_greeting = True
    leg.h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="расскажи о сервисе")]
    fresh = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.connect_realtime_ws", AsyncMock(return_value=fresh))

    await leg.h._cp_reconnect_session()

    assert leg.h.provider_ws is fresh and leg.h._reconnect_count == 1
    assert leg.h.state.waiting_for_initial_greeting is False  # no re-greeting on resume
    sent = leg.reconnect_sent()
    types = [m["type"] for m in sent]
    assert "session.update" in types  # config REALLY reached the fresh socket (real build path, not a mocked delegate)
    cfg = next(m for m in sent if m["type"] == "session.update")["session"]
    assert cfg["instructions"].startswith("BASE PROMPT") and "НЕ здоровайся заново" in cfg["instructions"]
    assert cfg["audio"]["input"]["turn_detection"] is not None  # VAD on immediately
    assert "conversation.item.create" in types and "response.create" in types  # pending caller turn re-driven
    driven = next(m for m in sent if m["type"] == "conversation.item.create")
    assert driven["item"]["content"][0]["text"] == "расскажи о сервисе"  # the real caller turn, uniform on both legs
    assert not any(GREETING_INSTRUCTION_PREFIX.strip() in orjson.dumps(m).decode() for m in sent)


def _stub_kb_retrieval(monkeypatch) -> None:
    async def _retrieve(query, store_id, model):
        return KbRetrieval(answer=f"grounded:{query}", input_tokens=8, output_tokens=4)

    monkeypatch.setattr("src.handlers.call_helpers.control_plane.retrieve_kb_answer", _retrieve)


def _attach_kb(leg: ParityLeg) -> ParityLeg:
    store = SimpleNamespace(vector_store_id="vs-parity")
    leg.h.assistant_config.llm_model = "speech-realtime-260528"
    leg.h.assistant_config.workspace_id = None
    if leg.name == "web":
        leg.h.tool_names = frozenset({"file_search"})
        leg.h.dispatcher = store
    else:
        leg.h.tools_executor = SimpleNamespace(tool_names=frozenset({"file_search"}), dispatcher=store)
    leg.h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="сколько стоит минута")]
    return leg


def _stub_email_compose(monkeypatch, composed: ComposedEmail):
    kiq = AsyncMock()
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.email_compose_agent.run",
        AsyncMock(return_value=SimpleNamespace(output=composed, usage=None)),
    )
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.send_notification_email_task.kiq", kiq)
    return kiq


def _attach_email(leg: ParityLeg) -> ParityLeg:
    leg.h.assistant_config.system_prompt = "Салон «Локон». Стрижка 1500 рублей."
    leg.h.assistant_config.workspace_id = None
    leg.h.assistant_config.enabled_builtin_tools = ["send_notification_email"]
    leg.h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="пришлите на ivan@example.com прайс")]
    return leg


def _stub_callback_extract(monkeypatch, extracted: ExtractedCallback):
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.callback_extract_agent.run",
        AsyncMock(return_value=SimpleNamespace(output=extracted, usage=None)),
    )


def _attach_callback(leg: ParityLeg, create_ok: bool = True) -> ParityLeg:
    leg.h.assistant_config.workspace_id = None
    leg.h.assistant_config.enabled_builtin_tools = ["schedule_callback"]
    leg.h.state.messages = [MessageInput(speaker=SpeakerEnum.CALLER, content="перезвоните завтра в 15:00")]
    leg.h._cp_create_callback = AsyncMock(return_value=create_ok)
    return leg


def _committed_actions(leg: ParityLeg) -> set[SideActionEnum]:
    return {action for action, _ in leg.h._completed_side_actions}


def _stub_message_extract(monkeypatch, captured: CapturedMessage):
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.message_extract_agent.run",
        AsyncMock(return_value=SimpleNamespace(output=captured, usage=None)),
    )


def _attach_message(leg: ParityLeg, send_ok: bool = True) -> ParityLeg:
    leg.h.assistant_config.workspace_id = None
    leg.h.assistant_config.enabled_builtin_tools = ["take_message"]
    leg.h.state.messages = [
        MessageInput(
            speaker=SpeakerEnum.CALLER,
            content="передайте, что интересует свадебный пакет",
        )
    ]
    leg.h._cp_send_captured_message = AsyncMock(return_value=send_ok)
    return leg


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_kb_turn_retrieves_off_band(monkeypatch, make_leg):
    _stub_kb_retrieval(monkeypatch)
    leg = _attach_kb(make_leg())

    await leg.response_done([{"content": [{"type": "output_text", "text": '{"query":"тарифы"}'}]}], heard=False)

    lines = leg.assistant_lines()
    assert KB_FILLER_LINE in lines  # a filler is spoken while retrieval runs
    assert any(ln.startswith("grounded:сколько стоит минута") for ln in lines)
    assert leg.recovery_fired() is False  # the off-band answer REPLACES the dead-turn re-prompt (no provider_ws drive)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_control_route_takes_precedence_over_kb(monkeypatch, make_leg):
    _stub_kb_retrieval(monkeypatch)
    leg = _attach_kb(make_leg())
    leg.h._apply_control_decision = AsyncMock()

    async def _route():
        return ControlOutcome(
            ControlAction.ROUTE,
            TeammateRef(assistant_id=uuid4(), name="Sales", description="d"),
            None,
        )

    leg.h._control_task = asyncio.ensure_future(_route())
    await leg.response_done([{"content": [{"type": "output_text", "text": '{"query":"тарифы"}'}]}], heard=False)

    leg.h._apply_control_decision.assert_awaited_once()  # the ROUTE applied
    assert leg.assistant_lines() == []  # ...and NO competing off-band KB answer from the current store


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_empty_text_after_file_search_retrieves(monkeypatch, make_leg):
    _stub_kb_retrieval(monkeypatch)
    leg = _attach_kb(make_leg())

    handled = await leg.recoverable_error(file_search_attempted=True)  # a silent file_search turn crashed

    assert handled is True
    assert any(ln.startswith("grounded:сколько стоит минута") for ln in leg.assistant_lines())  # answered off-band
    assert leg.recovery_fired() is False  # not a re-prompt
    assert leg.h._empty_text_streak == 0  # a file_search crash is not a session wedge → reconnect ladder untouched


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_empty_text_flake_without_file_search_reprompts(monkeypatch, make_leg):
    _stub_kb_retrieval(monkeypatch)
    leg = _attach_kb(make_leg())

    handled = await leg.recoverable_error(file_search_attempted=False)  # a generic Yandex "Empty text" flake

    assert handled is True
    assert leg.assistant_lines() == []  # NO off-band answer on a non-file_search turn
    assert leg.recovery_fired() is True  # the legacy dead-turn re-prompt
    assert leg.h._empty_text_streak == 1  # the sticky-loop reconnect ladder stays intact


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_off_band(monkeypatch, make_leg):
    kiq = _stub_email_compose(
        monkeypatch,
        ComposedEmail(
            should_send=True,
            email="ivan@example.com",
            subject="Услуги",
            body="Стрижка 1500.",
        ),
    )
    leg = _attach_email(make_leg())

    ok = await leg.h._cp_send_email()  # the control plane detected an email intent → execute off-band, in-call

    assert ok is True
    kiq.assert_awaited_once_with("ivan@example.com", "Услуги", "Стрижка 1500.")  # the send actually fired
    lines = leg.assistant_lines()
    assert EMAIL_FILLER_LINE in lines and EMAIL_SENT_LINE in lines  # filler covers latency, then a truthful confirm
    assert SideActionEnum.SEND_EMAIL in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_deduped_once_per_call(monkeypatch, make_leg):
    kiq = _stub_email_compose(
        monkeypatch,
        ComposedEmail(
            should_send=True,
            email="ivan@example.com",
            subject="s",
            body="b",
        ),
    )
    leg = _attach_email(make_leg())

    await leg.h._cp_send_email()
    kiq.reset_mock()
    ok = await leg.h._cp_send_email()  # control plane re-flags while the request is in view → must not re-send

    assert ok is False
    kiq.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_skips_without_address(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email=None, subject="s", body="b"))
    leg = _attach_email(make_leg())

    ok = await leg.h._cp_send_email()  # composer is the real gate: no valid address → truthful terminal line, no send

    assert ok is True  # spoke a truthful line (so the dead-turn path doesn't re-prompt on top of the filler)
    kiq.assert_not_awaited()
    assert SideActionEnum.SEND_EMAIL not in _committed_actions(leg)
    lines = leg.assistant_lines()
    assert EMAIL_SENT_LINE not in lines and EMAIL_UNAVAILABLE_LINE in lines


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_skips_malformed_address(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="ivan@example", subject="s", body="b"))
    leg = _attach_email(make_leg())

    ok = await leg.h._cp_send_email()

    assert ok is True
    kiq.assert_not_awaited()
    assert SideActionEnum.SEND_EMAIL not in _committed_actions(leg)
    lines = leg.assistant_lines()
    assert EMAIL_SENT_LINE not in lines and EMAIL_UNAVAILABLE_LINE in lines


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_normalizes_address_before_send(monkeypatch, make_leg):
    kiq = _stub_email_compose(
        monkeypatch,
        ComposedEmail(
            should_send=True,
            email=" Ivan@Example.COM ",
            subject="s",
            body="b",
        ),
    )
    leg = _attach_email(make_leg())

    ok = await leg.h._cp_send_email()

    assert ok is True
    kiq.assert_awaited_once()
    assert kiq.await_args.args[0] == "Ivan@example.com"  # stripped + domain-lowercased, not the raw transcription


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_control_tail_triggers_email(monkeypatch, make_leg):
    kiq = _stub_email_compose(
        monkeypatch,
        ComposedEmail(
            should_send=True,
            email="ivan@example.com",
            subject="s",
            body="b",
        ),
    )
    leg = _attach_email(make_leg())

    async def _decision():
        return ControlOutcome(action=ControlAction.STAY, target=None, usage=None, actions=[SideActionEnum.SEND_EMAIL])

    leg.h._control_task = asyncio.create_task(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=False, kb_query=None)

    kiq.assert_awaited_once()  # a send_email decision drives the off-band send through the shared control tail


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_records_cost(monkeypatch, make_leg):
    recorded = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_chat_completion", recorded)
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.send_notification_email_task.kiq", AsyncMock())
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.email_compose_agent.run",
        AsyncMock(
            return_value=SimpleNamespace(
                output=ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"),
                usage=SimpleNamespace(input_tokens=20, output_tokens=10),
            )
        ),
    )
    leg = _attach_email(make_leg())

    await leg.h._cp_send_email()

    recorded.assert_awaited_once()  # the extra compose call is metered, like KB retrieval and the control plane


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_skips_without_transcript(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    leg = _attach_email(make_leg())
    leg.h.state.messages = []  # nothing to compose from → skip before spending a compose call

    ok = await leg.h._cp_send_email()

    assert ok is False
    kiq.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_compose_failure_is_safe(monkeypatch, make_leg):
    kiq = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.send_notification_email_task.kiq", kiq)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.email_compose_agent.run",
        AsyncMock(side_effect=RuntimeError("down")),
    )
    leg = _attach_email(make_leg())

    ok = await leg.h._cp_send_email()  # a compose crash must degrade to a truthful no-send, never raise or send garbage

    assert ok is True  # spoke the truthful terminal line
    kiq.assert_not_awaited()
    assert SideActionEnum.SEND_EMAIL not in _committed_actions(leg)
    assert EMAIL_SENT_LINE not in leg.assistant_lines()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_enqueue_failure_is_not_confirmed(monkeypatch, make_leg):
    kiq = AsyncMock(side_effect=RuntimeError("broker down"))
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.send_notification_email_task.kiq", kiq)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.email_compose_agent.run",
        AsyncMock(
            return_value=SimpleNamespace(
                output=ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"), usage=None
            )
        ),
    )
    leg = _attach_email(make_leg())

    ok = await leg.h._cp_send_email()  # a broker failure must NEVER be confirmed as sent — the false-confirm we killed

    assert ok is True  # spoke a truthful «не получилось» line, not a false confirmation
    lines = leg.assistant_lines()
    assert EMAIL_SENT_LINE not in lines and EMAIL_UNAVAILABLE_LINE in lines
    assert SideActionEnum.SEND_EMAIL not in _committed_actions(leg)  # not latched → a later turn can retry


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_skips_when_tool_not_enabled(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    leg = _attach_email(make_leg())
    leg.h.assistant_config.enabled_builtin_tools = []  # workspace never enabled email → control plane must not send

    ok = await leg.h._cp_send_email()

    assert ok is False
    kiq.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_off_band(monkeypatch, make_leg):
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso="2099-01-02T15:00:00", notes="обсудить запись"))
    leg = _attach_callback(make_leg())

    ok = await leg.h._cp_schedule_callback()  # control plane detected a callback intent → execute off-band, in-call

    assert ok is True
    leg.h._cp_create_callback.assert_awaited_once()  # the callback was actually created (per-leg seam)
    assert CALLBACK_SCHEDULED_LINE in leg.assistant_lines()  # truthful confirm only after creation
    assert SideActionEnum.SCHEDULE_CALLBACK in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_no_time_is_not_confirmed(monkeypatch, make_leg):
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso=None))  # extractor found no usable time
    leg = _attach_callback(make_leg())

    ok = await leg.h._cp_schedule_callback()

    assert ok is True  # spoke a truthful terminal line, not a false "scheduled"
    leg.h._cp_create_callback.assert_not_awaited()
    lines = leg.assistant_lines()
    assert CALLBACK_SCHEDULED_LINE not in lines and CALLBACK_UNAVAILABLE_LINE in lines
    assert SideActionEnum.SCHEDULE_CALLBACK not in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_past_time_is_rejected(monkeypatch, make_leg):
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso="2000-01-01T10:00:00"))  # in the past
    leg = _attach_callback(make_leg())

    ok = await leg.h._cp_schedule_callback()

    assert ok is True and CALLBACK_UNAVAILABLE_LINE in leg.assistant_lines()
    leg.h._cp_create_callback.assert_not_awaited()  # parse_local_future_iso rejects a past datetime before creation


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_creation_failure_is_not_confirmed(monkeypatch, make_leg):
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso="2099-01-02T15:00:00"))
    leg = _attach_callback(make_leg(), create_ok=False)  # the per-leg create failed

    ok = await leg.h._cp_schedule_callback()

    assert ok is True  # truthful terminal line, never a false "scheduled"
    lines = leg.assistant_lines()
    assert CALLBACK_SCHEDULED_LINE not in lines and CALLBACK_UNAVAILABLE_LINE in lines
    assert SideActionEnum.SCHEDULE_CALLBACK not in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_deduped_once_per_call(monkeypatch, make_leg):
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso="2099-01-02T15:00:00"))
    leg = _attach_callback(make_leg())

    await leg.h._cp_schedule_callback()
    leg.h._cp_create_callback.reset_mock()
    ok = await leg.h._cp_schedule_callback()  # control re-flags while the request is in view → must not re-create

    assert ok is False
    leg.h._cp_create_callback.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_send_email_correction_resends_to_new_address(monkeypatch, make_leg):
    kiq = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.send_notification_email_task.kiq", kiq)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.email_compose_agent.run",
        AsyncMock(
            side_effect=[
                SimpleNamespace(
                    output=ComposedEmail(should_send=True, email="ivan@example.com", subject="s", body="b"),
                    usage=None,
                ),
                SimpleNamespace(
                    output=ComposedEmail(should_send=True, email="igor@example.com", subject="s", body="b"),
                    usage=None,
                ),
            ]
        ),
    )
    leg = _attach_email(make_leg())

    await leg.h._cp_send_email()  # first confirmed address
    ok = await leg.h._cp_send_email()  # caller CORRECTED the address → the new one must send, not be dropped

    assert ok is True
    assert kiq.await_args_list[-1].args[0] == "igor@example.com"  # the corrected address actually went out
    assert SideActionEnum.SEND_EMAIL in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_correction_reschedules(monkeypatch, make_leg):
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.callback_extract_agent.run",
        AsyncMock(
            side_effect=[
                SimpleNamespace(output=ExtractedCallback(datetime_iso="2099-01-02T15:00:00"), usage=None),
                SimpleNamespace(output=ExtractedCallback(datetime_iso="2099-01-02T17:00:00"), usage=None),
            ]
        ),
    )
    leg = _attach_callback(make_leg())

    await leg.h._cp_schedule_callback()  # first confirmed time
    ok = await leg.h._cp_schedule_callback()  # caller CORRECTED the time → re-create, not drop

    assert ok is True
    assert leg.h._cp_create_callback.await_count == 2  # the corrected time was actually scheduled


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_unconfirmed_action_is_not_committed(monkeypatch, make_leg):
    kiq = _stub_email_compose(
        monkeypatch,
        ComposedEmail(
            should_send=True,
            email="ivan@example.com",
            subject="s",
            body="b",
        ),
    )
    leg = _attach_email(make_leg())

    async def _decision():
        return ControlOutcome(action=ControlAction.STAY, target=None, usage=None, actions=[])

    leg.h._control_task = asyncio.create_task(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=True, kb_query=None)

    kiq.assert_not_awaited()  # nothing confirmed → nothing sent


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_take_message_records_cost_as_message_extract(monkeypatch, make_leg):
    recorded = AsyncMock()
    monkeypatch.setattr("src.handlers.call_helpers.control_plane.CostService.record_chat_completion", recorded)
    monkeypatch.setattr(
        "src.handlers.call_helpers.control_plane.message_extract_agent.run",
        AsyncMock(
            return_value=SimpleNamespace(
                output=CapturedMessage(should_capture=True, summary="свадебный пакет", caller_name="Иван"),
                usage=SimpleNamespace(input_tokens=15, output_tokens=8),
            )
        ),
    )
    leg = _attach_message(make_leg())

    await leg.h._cp_take_message()

    recorded.assert_awaited_once()
    # The extractor is its own agent — its cost must NOT be booked as EMAIL_COMPOSE (the copy-paste it came from).
    assert recorded.await_args.args[2] is CostCategoryEnum.MESSAGE_EXTRACT


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_take_message_off_band(monkeypatch, make_leg):
    _stub_message_extract(
        monkeypatch,
        CapturedMessage(
            should_capture=True,
            summary="свадебный пакет",
            caller_name="Иван",
        ),
    )
    leg = _attach_message(make_leg())

    ok = await leg.h._cp_take_message()  # control plane detected a message intent → summarise + notify off-band

    assert ok is True
    leg.h._cp_send_captured_message.assert_awaited_once_with("свадебный пакет", "Иван")  # per-leg send fired
    assert TAKE_MESSAGE_SENT_LINE in leg.assistant_lines()  # truthful confirm only after the send
    assert SideActionEnum.TAKE_MESSAGE in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_take_message_no_content_is_not_confirmed(monkeypatch, make_leg):
    _stub_message_extract(monkeypatch, CapturedMessage(should_capture=False))  # extractor found no real message
    leg = _attach_message(make_leg())

    ok = await leg.h._cp_take_message()

    assert ok is True  # spoke a truthful terminal line, not a false "передал"
    leg.h._cp_send_captured_message.assert_not_awaited()
    lines = leg.assistant_lines()
    assert TAKE_MESSAGE_SENT_LINE not in lines and TAKE_MESSAGE_UNAVAILABLE_LINE in lines
    assert SideActionEnum.TAKE_MESSAGE not in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_take_message_send_failure_is_not_confirmed(monkeypatch, make_leg):
    _stub_message_extract(monkeypatch, CapturedMessage(should_capture=True, summary="свадебный пакет"))
    leg = _attach_message(make_leg(), send_ok=False)  # the per-leg send failed (e.g. no recipients configured)

    ok = await leg.h._cp_take_message()

    assert ok is True and TAKE_MESSAGE_UNAVAILABLE_LINE in leg.assistant_lines()  # never a false "передал"
    assert SideActionEnum.TAKE_MESSAGE not in _committed_actions(leg)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_take_message_deduped_once_per_call(monkeypatch, make_leg):
    _stub_message_extract(monkeypatch, CapturedMessage(should_capture=True, summary="свадебный пакет"))
    leg = _attach_message(make_leg())

    await leg.h._cp_take_message()
    leg.h._cp_send_captured_message.reset_mock()
    ok = await leg.h._cp_take_message()  # control re-flags the same message → must not double-notify

    assert ok is False
    leg.h._cp_send_captured_message.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_take_message_skips_when_tool_not_enabled(monkeypatch, make_leg):
    _stub_message_extract(monkeypatch, CapturedMessage(should_capture=True, summary="свадебный пакет"))
    leg = _attach_message(make_leg())
    leg.h.assistant_config.enabled_builtin_tools = []  # never enabled → control plane must not capture

    ok = await leg.h._cp_take_message()

    assert ok is False
    leg.h._cp_send_captured_message.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_schedule_callback_skips_when_tool_not_enabled(monkeypatch, make_leg):
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso="2099-01-02T15:00:00"))
    leg = _attach_callback(make_leg())
    leg.h.assistant_config.enabled_builtin_tools = []  # never enabled → control plane must not schedule

    ok = await leg.h._cp_schedule_callback()

    assert ok is False
    leg.h._cp_create_callback.assert_not_awaited()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_control_tail_dispatches_multiple_side_actions(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    _stub_callback_extract(monkeypatch, ExtractedCallback(datetime_iso="2099-01-02T15:00:00"))
    leg = _attach_email(make_leg())
    leg.h.assistant_config.enabled_builtin_tools = ["send_notification_email", "schedule_callback"]
    create = AsyncMock(return_value=True)
    leg.h._cp_create_callback = create

    async def _decision():
        return ControlOutcome(
            action=ControlAction.STAY,
            target=None,
            usage=None,
            actions=[SideActionEnum.SEND_EMAIL, SideActionEnum.SCHEDULE_CALLBACK],
        )

    leg.h._control_task = asyncio.create_task(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=False, kb_query=None)

    kiq.assert_awaited_once()  # both side-actions on one turn fire through the shared registry
    create.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_side_action_does_not_starve_same_turn_kb(monkeypatch, make_leg):
    _stub_kb_retrieval(monkeypatch)
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    leg = _attach_kb(_attach_email(make_leg()))
    leg.h.assistant_config.enabled_builtin_tools = ["send_notification_email"]

    async def _decision():
        return ControlOutcome(action=ControlAction.STAY, target=None, usage=None, actions=[SideActionEnum.SEND_EMAIL])

    leg.h._control_task = asyncio.create_task(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=False, kb_query="тарифы")

    kiq.assert_awaited_once()  # the email side-action fired
    assert any(ln.startswith("grounded:тарифы") for ln in leg.assistant_lines())  # ...AND the KB read was answered


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_end_with_pending_action_commits_before_hangup(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    leg = _attach_email(make_leg())

    async def _decision():
        return ControlOutcome(ControlAction.END, None, None, actions=[SideActionEnum.SEND_EMAIL])

    leg.h._control_task = asyncio.ensure_future(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=True, kb_query=None)

    kiq.assert_awaited_once()  # the email committed...
    assert SideActionEnum.SEND_EMAIL in _committed_actions(leg)
    assert leg.ended() is True  # ...and the call still ended (side-actions run before the flow action in the tail)


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_kb_action_route_interleaved_in_one_turn(monkeypatch, make_leg):
    _stub_kb_retrieval(monkeypatch)
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    leg = _attach_kb(_attach_email(make_leg()))
    leg.h._apply_control_decision = AsyncMock()  # don't drive a real swap; just assert the flow action was reached

    async def _decision():
        return ControlOutcome(
            ControlAction.ROUTE,
            TeammateRef(assistant_id=uuid4(), name="Sales", description="d"),
            None,
            actions=[SideActionEnum.SEND_EMAIL],
        )

    leg.h._control_task = asyncio.ensure_future(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=True, kb_query="тарифы")

    kiq.assert_awaited_once()
    leg.h._apply_control_decision.assert_awaited_once()
    assert not any(ln.startswith("grounded:") for ln in leg.assistant_lines())


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_confirmed_action_fires_even_if_caller_barges_in(monkeypatch, make_leg):
    kiq = _stub_email_compose(monkeypatch, ComposedEmail(should_send=True, email="a@b.com", subject="s", body="b"))
    leg = _attach_email(make_leg())
    leg.set_caller_speaking(True)

    async def _decision():
        return ControlOutcome(ControlAction.STAY, None, None, actions=[SideActionEnum.SEND_EMAIL])

    leg.h._control_task = asyncio.ensure_future(_decision())
    await leg.h._cp_apply_control_tail(is_greeting=False, produced=True, kb_query=None)

    kiq.assert_awaited_once()  # pins the contract: a confirmed irreversible action is not vetoed by a barge-in


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_routing_is_capped_no_runaway_handoffs(make_leg):
    leg = make_leg()
    leg.h._cp_swap = AsyncMock()
    leg.h.transfer_count = MAX_TRANSFERS_PER_CALL  # already at the ceiling

    await leg.h._apply_route(TeammateRef(assistant_id=uuid4(), name="Sales", description="d"))

    leg.h._cp_swap.assert_not_awaited()  # the cap blocks the next hop before any swap/DB work
    assert leg.h.transfer_count == MAX_TRANSFERS_PER_CALL  # unchanged
