import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import orjson
import pytest

from src.ai.agents.control_agent import ControlAction
from src.ai.control import ControlOutcome
from src.enums.assistant import VadModeEnum, YandexAmpluaEnum, YandexVoiceEnum
from src.enums.telephony import SpeakerEnum
from src.handlers.call import CallWebSocketHandler
from src.handlers.call_helpers.control_plane import GOODBYE_LINE, IDLE_FAREWELL_LINE, IDLE_REENGAGE_LINE
from src.handlers.call_helpers.events import OpenAIEventDispatcher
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
    h.assistant_config.vad_mode = VadModeEnum.MEDIUM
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
        vad_mode=VadModeEnum.MEDIUM,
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
    leg.h._idle_nudge_in_flight = True  # our nudge/goodbye is playing

    await leg.echo_barrage("вы всё ещё на связи")  # speech_started/stopped + a transcript of our own words

    assert leg.activity == 100.0  # silence clock NOT reset → the hangup still progresses
    assert leg.idle_reengaged is True  # check-in NOT re-armed
    assert leg.caller_speaking is False  # echo did not flip the speaking latch
    assert leg.assistant_lines() == []  # echo NOT committed as anyone's turn
    assert leg.speaking_toggles() == []  # (web) no spurious user_speaking event pushed during self-speech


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
