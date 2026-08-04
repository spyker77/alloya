import asyncio
import base64
import contextlib
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import orjson
import pytest
from tests.handlers._factories import make_call_handler, make_web_handler

from src.enums.assistant import OpenAIVoiceEnum
from src.enums.telephony import CallDirectionEnum
from src.handlers.call_helpers import control_plane as control_plane_module
from src.handlers.call_helpers.clock import ConversationClock
from src.handlers.call_helpers.constants import LIMITS
from src.handlers.call_helpers.control_plane import PROVIDER_STALLED_LINE
from src.handlers.call_helpers.messages import MessageBuilder
from src.handlers.call_helpers.realtime_provider import OpenAIRealtimeProvider, YandexRealtimeProvider
from src.handlers.call_helpers.state import CallState, HangupState, TokenUsage
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.handlers.call_helpers.turn_engine import TurnEngine
from src.handlers.call_helpers.write_ledger import write_key
from src.handlers.web_call import WebCallState
from src.schemas.call import AssistantConfig, TeammateRef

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
        voice=OpenAIVoiceEnum.ALLOY,
        teammates=list(teammates),
    )


B_REF = TeammateRef(assistant_id=B_ID, name="Техподдержка", description="технические вопросы")
C_REF = TeammateRef(assistant_id=C_ID, name="Чужой", description="из другой команды")
D_REF = TeammateRef(assistant_id=D_ID, name="Продажи", description="тарифы и оплата")
COORDINATOR = _cfg("Координатор", A_ID, TEAM, teammates=[B_REF, D_REF])
SPECIALIST = _cfg("Техподдержка", B_ID, TEAM, teammates=[D_REF])  # same team → routable, can route onward
SALES = _cfg("Продажи", D_ID, TEAM)  # a THIRD same-team specialist, for multi-hop chains
FOREIGN = _cfg("Чужой", C_ID, FOREIGN_TEAM)  # different team → must be rejected
_CONFIG_BY_ID = {B_ID: SPECIALIST, C_ID: FOREIGN, D_ID: SALES}


@pytest.fixture(autouse=True)
def _patch_swap_leaves(monkeypatch):
    # _apply_route loads the target through CallService inside a db_context; return our in-memory roster instead.
    async def _load(assistant_id, workspace_id):
        return _CONFIG_BY_ID.get(assistant_id)

    monkeypatch.setattr(
        control_plane_module,
        "CallService",
        lambda db: SimpleNamespace(load_assistant_config=AsyncMock(side_effect=_load)),
    )
    monkeypatch.setattr("src.handlers.call.persist_call_record", AsyncMock())  # telephony config-history db write


class TeamLeg:
    """A real handler + a uniform probe over its handoff-facing surfaces, so one spec reads identically on both."""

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
        return any(  # telephony records a "Передано специалисту: …" system line in the transcript
            c.args and "Передано специалисту" in getattr(c.args[0], "content", "")
            for c in self.h.update_call_messages.call_args_list
        )

    def reply_driven(self) -> bool:  # the post-swap response.create that makes the new assistant answer
        return any(
            c.args and orjson.loads(c.args[0]).get("type") == "response.create"
            for c in self.h.provider_ws.send.call_args_list
        )

    def forced_steering(self) -> list[dict]:  # response.create carrying a tool_choice / instructions override
        sent = [orjson.loads(c.args[0]) for c in self.h.provider_ws.send.call_args_list if c.args]
        return [p for p in sent if p.get("type") == "response.create" and p.get("response")]

    async def dead_turn(self) -> None:  # a response.done that produced nothing, with no control decision pending
        await self.h._cp_apply_control_tail(False, False, None)

    async def provider_audio_reaches_caller(self) -> None:
        delta = base64.b64encode(b"\x00" * 640).decode()
        if self.name == "telephony":  # only the TRANSPORT is mocked (factory) — the real accounting must run
            await self.h._handle_audio_delta_event({"delta": delta, "item_id": "i1"})
        else:
            await self.h._handle_openai_message(
                {"type": "response.output_audio.delta", "delta": delta, "item_id": "i1", "response_id": "r1"}
            )

    def spy_on_vad(self) -> AsyncMock:
        spy = AsyncMock()
        self.h._cp_enable_caller_vad = spy
        return spy

    async def caller_barges_in(self) -> None:
        self.h.turn.begin_response("resp-item")
        if self.name == "telephony":
            self.h.state.response_start_timestamp = 0
            self.h.state.latest_media_timestamp = 1200
            self.h.telephony = SimpleNamespace(send_clear=AsyncMock())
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


def _telephony_leg() -> TeamLeg:
    h = make_call_handler()
    h.call_id = "team-tel"
    h.turn = TurnEngine()
    h.clock = ConversationClock()
    h.turn.discarded_item_id = None
    h.state = CallState()
    h.state.latest_media_timestamp = 1000
    h.hangup_state = HangupState()
    h.tokens = TokenUsage()
    h.realtime = YandexRealtimeProvider()
    h.recorder = None
    h.live_manager = None
    h.assistant_config = COORDINATOR
    h.active_assistant_id = A_ID
    h.transfer_count = 0
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h._dead_turn_recovered = False
    h.websocket = AsyncMock()
    h.provider_ws = AsyncMock()
    h.call = SimpleNamespace(
        id=uuid4(),
        workspace_id=WORKSPACE,
        currency="RUB",
        call_variables=None,
        assistant_id=A_ID,
        assistant_config={"name": "Координатор"},
        started_at=None,
        assistant_config_history=None,
        direction=CallDirectionEnum.INCOMING,
        called_number="+79990000000",
        outgoing_number="+74950000000",
    )
    h.update_call_messages = AsyncMock()
    h.tools_executor = CallToolsExecutor(h)
    h.lifecycle_manager = SimpleNamespace(drain_playback=AsyncMock())
    h._cp_play_reengagement = AsyncMock()
    return TeamLeg("telephony", h)


def _web_leg() -> TeamLeg:
    h = make_web_handler()
    h.session_id = "team-web"
    h.state = WebCallState(session_id="team-web")
    h.turn = TurnEngine()
    h.clock = ConversationClock()
    h.realtime = OpenAIRealtimeProvider()
    h.assistant_config = COORDINATOR
    h.assistant_id = A_ID
    h.transfer_count = 0
    h._control_task = None
    h._last_control_caller_msg = None
    h._routed_this_utterance = False
    h._dead_turn_recovered = False
    h.provider_ws = AsyncMock()
    h.send_to_browser = AsyncMock()
    h._cp_enable_caller_vad = AsyncMock()
    h._cp_play_reengagement = AsyncMock()
    return TeamLeg("web", h)


LEGS = [_web_leg, _telephony_leg]
LEG_IDS = ["web", "telephony"]


# 1. single handoff A→B: the swap actually happens, is announced, and the new assistant is driven to answer
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_single_handoff_swaps_announces_and_drives_reply(make_leg):
    leg = make_leg()

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"  # the active assistant is now the specialist (REAL swap ran)
    assert leg.transfer_count == 1
    assert leg.handoff_announced() is True  # web browser event / telephony transcript line
    assert leg.routed_this_utterance is True  # loop guard armed for the rest of this utterance
    assert leg.reply_driven() is False  # the reply is DEFERRED — not raced against the swap's session.update
    assert leg.reply_pending is True

    await leg.session_updated()  # provider ACKs the new session → NOW drive the specialist's first reply
    assert leg.reply_driven() is True
    assert leg.reply_pending is False


# 2. a target on ANOTHER team is rejected — never swap to someone outside the roster
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_cross_team_target_rejected(make_leg):
    leg = make_leg()

    await leg.route(C_REF)  # C belongs to FOREIGN_TEAM

    assert leg.active_name == "Координатор"  # no swap
    assert leg.transfer_count == 0
    assert leg.handoff_announced() is False


# 3. transfer budget exhausted → the route is dropped, but the caller is NOT stranded: the call sticks with A
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_budget_exhausted_sticks_with_current_assistant(make_leg):
    leg = make_leg()
    leg.h.transfer_count = LIMITS.MAX_TRANSFERS_PER_CALL  # cap already hit

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"  # no swap
    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL  # unchanged
    assert leg.ended is False  # graceful stickiness, not a dead/stranded call


# 4. a route classified while the caller is mid-utterance defers entirely (re-decided once they stop)
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_route_deferred_while_caller_speaking(make_leg):
    leg = make_leg()
    leg.set_caller_speaking(True)

    await leg.route(B_REF)

    assert leg.active_name == "Координатор"  # no swap over a talking caller
    assert leg.transfer_count == 0
    assert leg.reply_driven() is False
    assert leg.routed_this_utterance is False  # must re-decide once the utterance completes


# 5. one transfer per utterance: after a swap, a growing-prefix increment of the SAME utterance can't re-route
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_one_transfer_per_utterance(make_leg):
    leg = make_leg()
    await leg.route(B_REF)
    assert leg.routed_this_utterance is True

    leg.h._last_control_caller_msg = "переведите на"
    leg.h._launch_control_decision([MessageBuilder.caller_message("переведите на техподдержку пожалуйста")])
    assert leg.h._control_task is None  # same utterance, already routed → no second decision launched

    leg.h._launch_control_decision([MessageBuilder.caller_message("а ещё вопрос по оплате")])
    assert leg.routed_this_utterance is False  # a genuinely new utterance re-opens routing
    assert leg.h._control_task is not None
    leg.h._cancel_pending_control()  # neutralized decide_action would return STAY; don't leak the task


# 6. drain-before-swap: DELETED. It mocked _cp_drain_playback + _cp_swap — the two methods under test — and then
# asserted that Python ran two adjacent awaits top-to-bottom. Green by construction; it could not fail on real drift.


# 7. conversation history is carried across the swap — the specialist inherits the caller's already-asked question
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_history_preserved_across_swap(make_leg):
    leg = make_leg()
    leg.seed_history()
    before = leg.message_count()

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.message_count() >= before  # the swap never WIPES the transcript (new assistant has context)
    assert leg.h.state.messages[0].content == "хочу узнать про скидку на годовой тариф"


# 8. if the caller STARTS speaking during the drain, the swap still lands but the forced reply is skipped
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_post_swap_reply_skipped_when_caller_speaks_during_supersede(make_leg):
    leg = make_leg()

    async def _drain_then_caller_speaks() -> None:
        leg.set_caller_speaking(True)  # caller barges in while the coordinator's line drains

    leg.h._cp_supersede_playback = AsyncMock(side_effect=_drain_then_caller_speaks)

    await leg.route(B_REF)
    await leg.session_updated()  # even once the session is acked, the caller is now speaking → suppress the reply

    assert leg.active_name == "Техподдержка"  # the swap still happened (caller wasn't speaking at the entry gate)
    assert leg.reply_pending is False  # never armed — caller was already speaking when the swap completed
    assert leg.reply_driven() is False  # ...and no forced response.create (server VAD owns the turn)


# 8b. a handoff re-arms the caller-turn state: idle clock reset + dead-turn recovery re-armed for the specialist
# (found in the live eval: without this, the idle nudge collided with the swap and the specialist's dropped first
# reply couldn't recover → caller heard silence after "соединяю со специалистом")
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_handoff_rearms_idle_and_dead_turn_recovery(make_leg):
    leg = make_leg()
    leg.h._idle_reengaged = True  # coordinator had already fired its idle check-in
    leg.h._dead_turn_recovered = True  # ...and already spent its one dead-turn recovery

    await leg.route(B_REF)

    assert leg.active_name == "Техподдержка"
    assert leg.h._idle_reengaged is False  # specialist gets a fresh idle window (no nudge colliding with the swap)
    assert leg.h._dead_turn_recovered is False  # specialist's dropped first reply can be re-prompted


# 9. multi-hop chain A→B→C: a specialist can hand ONWARD to a third same-team teammate
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_multi_hop_chain(make_leg):
    leg = make_leg()

    await leg.route(B_REF)  # coordinator → техподдержка
    assert leg.active_name == "Техподдержка"

    await leg.route(D_REF)  # техподдержка → продажи (onward, still same team)

    assert leg.active_name == "Продажи"
    assert leg.transfer_count == 2  # two hops counted


# 10. the transfer cap holds across a real chain: the 4th hop is refused, call sticks with the 3rd assistant
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_transfer_cap_holds_across_a_chain(make_leg):
    leg = make_leg()

    await leg.route(B_REF)  # hop 1 → Техподдержка
    await leg.route(D_REF)  # hop 2 → Продажи
    await leg.route(B_REF)  # hop 3 → Техподдержка (cap reached)
    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert leg.active_name == "Техподдержка"

    await leg.route(D_REF)  # hop 4 → refused

    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL  # not incremented past the cap
    assert leg.active_name == "Техподдержка"  # still the 3rd assistant — no runaway ping-pong
    assert leg.ended is False


# 11. the write ledger belongs to the CALL, so a handoff must retarget the dispatcher, never replace it
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_write_ledger_survives_a_handoff(make_leg):
    leg = make_leg()
    ledger = leg.dispatcher.ledger
    ledger.reserve(write_key("yclients_book_appointment", {"service_id": 42}), True)

    await leg.route(B_REF)

    assert leg.dispatcher.ledger is ledger, "the handoff reset the cap and the idempotency record"
    assert leg.dispatcher.ledger.writes == 1
    assert leg.dispatcher.ctx.assistant_config.name == "Техподдержка"  # but it IS pointing at the new assistant


# 12. a route that cannot happen must SAY so — the model already promised a specialist
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_refused_route_is_audible_to_the_caller(make_leg):
    leg = make_leg()
    for _ in range(LIMITS.MAX_TRANSFERS_PER_CALL):
        await leg.route(B_REF)
        leg.h._routed_this_utterance = False
    spoken_before = leg.reengagement_lines()

    await leg.route(D_REF)  # over the cap

    assert leg.transfer_count == LIMITS.MAX_TRANSFERS_PER_CALL
    assert len(leg.reengagement_lines()) == len(spoken_before) + 1, "the caller was left waiting in silence"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_cross_team_route_is_audible_to_the_caller(make_leg):
    leg = make_leg()
    spoken_before = leg.reengagement_lines()

    await leg.route(C_REF)  # C belongs to FOREIGN_TEAM

    assert leg.active_name == "Координатор"  # still refused
    assert len(leg.reengagement_lines()) == len(spoken_before) + 1


# 13. the swap window: a tool call the OUTGOING assistant authored must never run against the INCOMING
# assistant's connections. build_tools already UNIONS write classifications because the model keeps holding the
# previous tool list; entitlement needs the same treatment, and a generation is what carries it across the
# spawn→execute gap that the off-loop runner opens.
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_tool_call_authored_before_the_swap_is_never_dispatched(make_leg):
    leg = make_leg()
    leg.stub_tool_execution()
    authored_under = leg.h._cp_tool_generation()

    await leg.route(B_REF)  # the swap retargets the dispatcher onto Техподдержка's connections
    await leg.spawn_tool_call(authored_under)
    leg.dispatcher.execute_integration_tool.assert_not_awaited()
    leg.dispatcher.execute_mcp_tool.assert_not_awaited()


# 13b. ...and the guard is an epoch, not a mute: the specialist's own tool calls still run
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_tool_call_authored_after_the_swap_still_runs(make_leg):
    leg = make_leg()
    leg.stub_tool_execution()

    await leg.route(B_REF)
    await leg.spawn_tool_call(leg.h._cp_tool_generation())
    leg.dispatcher.execute_integration_tool.assert_awaited_once()


# 14. the same window on the steering side: between the swap's session.update and the provider's ack we do not
# know which instructions/tools the session holds, so nothing forces a tool_choice into it. Deferred, not spent.
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_no_forced_steering_between_the_swap_and_its_ack(make_leg):
    leg = make_leg()
    await leg.route(B_REF)
    leg.h._cancel_post_swap_fallback()  # hold the window open; the 1.5s timer must not settle it mid-assert

    await leg.dead_turn()

    assert leg.forced_steering() == [], "a forced tool_choice was sent into an unconfirmed session"
    assert leg.h._dead_turn_recovered is False  # deferred, so the specialist still gets its one recovery

    await leg.session_updated()
    await leg.dead_turn()

    assert leg.forced_steering() != []  # once the session is confirmed, recovery works exactly as before


# 15. the incoming assistant's MCP servers are probed WHILE the outgoing line drains, not after it
@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_tool_prewarm_overlaps_the_playback_supersede(make_leg):
    leg = make_leg()
    order: list[str] = []

    async def _drain() -> None:
        order.append("drain-start")
        await asyncio.sleep(0.02)
        order.append("drain-end")

    async def _prewarm(target_config) -> None:
        order.append("prewarm-start")
        await asyncio.sleep(0.02)
        order.append("prewarm-end")

    leg.h._cp_supersede_playback = _drain
    leg.h._cp_prewarm_tools = _prewarm

    await leg.route(B_REF)

    assert order.index("prewarm-start") < order.index("drain-end"), "the probe waited for the drain to finish"
    assert leg.active_name == "Техподдержка"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_swap_supersedes_audio_and_never_waits_for_the_grace_drain(monkeypatch, make_leg):
    leg = make_leg()
    calls: list[str] = []
    leg.h._cp_supersede_playback = AsyncMock(side_effect=lambda: calls.append("supersede"))
    leg.spy_on_real_drain(calls)
    leg.h._cp_prewarm_tools = AsyncMock()

    await leg.route(B_REF)

    assert "supersede" in calls, (
        "a swap must DROP the audio in flight: the caller's new request already replaced the answer being "
        "spoken, and waiting it out lost the handoff entirely (measured on both a KB and an MCP scenario)"
    )
    assert "drain" not in calls, (
        "the grace drain belongs to END/hangup (WEB_HANGUP_GRACE=15s, TELEPHONY_HANGUP_GRACE) — reusing a "
        "hangup primitive for a swap is what dropped the route"
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_caller_turn_arms_the_response_debt(make_leg):
    leg = make_leg()

    leg.h._cp_on_caller_turn()

    assert leg.h._cp_owed_since > 0.0, (
        "both legs must owe the caller a reply the moment they stop speaking — a recovery spawned from a "
        "provider event cannot fire when the provider sends nothing at all"
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_greeting_owes_the_caller_on_both_legs(make_leg):
    leg = make_leg()

    leg.h._cp_owe_the_caller()

    assert leg.h._cp_owed_since > 0.0, (
        "the greeting is an obligation like any other; while arming was a call site somebody had to "
        "remember, the greeting path was the one nobody did"
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_audio_out_pays_the_debt_on_both_legs(make_leg):
    leg = make_leg()

    leg.h.turn.last_audio_out_monotonic = 100.0
    assert leg.h._cp_response_debt_open(armed_at=50.0) is False, "audio after arming pays the debt"
    assert leg.h._cp_response_debt_open(armed_at=150.0) is True, "audio from a PREVIOUS turn must not pay it"


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_wedged_session_is_reconnected_on_both_legs(make_leg):
    leg = make_leg()
    leg.h._reconnect_count = 0

    await leg.h._cp_escalate_unresponsive_session()

    assert leg.h._reconnect_requested is True, (
        "before this, _reconnect_requested was set in exactly ONE place — the empty-text ladder — so any "
        "other way a session can wedge had no route to a reconnect on either leg"
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_spent_leg_ends_rather_than_holding_a_silent_caller(make_leg):
    leg = make_leg()
    leg.h._reconnect_count = LIMITS.MAX_SESSION_RECONNECTS
    leg.h._cp_play_reengagement = AsyncMock(return_value=True)
    leg.h._cp_apply_end = AsyncMock()

    await leg.h._cp_escalate_unresponsive_session()

    leg.h._cp_play_reengagement.assert_awaited_once_with(PROVIDER_STALLED_LINE)
    leg.h._cp_apply_end.assert_awaited_once()


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_real_provider_audio_settles_the_debt_on_both_legs(make_leg):
    leg = make_leg()
    armed_at = leg.h.turn._now()

    await leg.provider_audio_reaches_caller()

    assert leg.h._cp_response_debt_open(armed_at) is False, (
        "the caller HEARD the answer, so the response-owed ladder must stand down. Telephony set only "
        "turn.audio_forwarded and never turn.last_audio_out_monotonic, so its debt was never discharged: "
        "every healthy phone turn would be re-driven at RESPONSE_OWED_DEADLINE and reconnected at 2x it, "
        "speaking the reconnect bridge over a working conversation. The old parity test missed it by "
        "ASSIGNING last_audio_out_monotonic instead of driving audio."
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_real_silence_loop_drives_the_debt_on_both_legs(make_leg, monkeypatch):
    leg = make_leg()
    fast = replace(
        control_plane_module.TIMEOUTS,
        PROVIDER_QUIET_DEADLINE=0.0,
        SILENCE_CHECK_INTERVAL=0.01,
    )
    monkeypatch.setattr(control_plane_module, "TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.call.TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.web_call.TIMEOUTS", fast)
    leg.h.turn.audio_forwarded = False
    leg.h._cp_on_caller_turn()

    loop = asyncio.create_task(leg.h._silence_monitor_loop())
    await asyncio.sleep(0.08)
    leg.h.state.finalized = True
    loop.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await loop

    assert leg.h._cp_redriven is True, (
        "the loop must actually reach the tick on this leg — a tick that raises inside it is swallowed by "
        "nothing and kills the loop, taking the re-drive, the reconnect, the idle nudge and the silence "
        "hangup down with it"
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_the_real_loop_reaches_the_greeting_rung_on_both_legs(make_leg, monkeypatch):
    leg = make_leg()
    fast = replace(
        control_plane_module.TIMEOUTS,
        PROVIDER_QUIET_DEADLINE=0.0,
        SILENCE_CHECK_INTERVAL=0.01,
    )
    monkeypatch.setattr(control_plane_module, "TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.call.TIMEOUTS", fast)
    monkeypatch.setattr("src.handlers.web_call.TIMEOUTS", fast)
    leg.h.turn.audio_forwarded = False
    leg.h.state.waiting_for_initial_greeting = True
    vad = leg.spy_on_vad()
    leg.h._cp_owe_the_caller()

    loop = asyncio.create_task(leg.h._silence_monitor_loop())
    await asyncio.sleep(0.08)
    leg.h.state.finalized = True
    loop.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await loop

    (
        vad.assert_awaited(),
        (
            "the greeting rung did not actually unmute the caller on this leg. The tick swallows exceptions so "
            "the loop survives, which means a per-leg wiring error here is invisible unless the EFFECT is "
            "asserted — the caller is left muted on a line that produced no audio at all"
        ),
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_barged_in_turn_is_marked_cut_on_both_legs(make_leg):
    leg = make_leg()

    await leg.caller_barges_in()

    assert leg.h.turn.was_interrupted() is True, (
        "telephony truncates at the carrier media clock but never stored that position as heard_ms, so "
        "was_interrupted() was permanently False: every barged-in turn was persisted — and fed to sentiment, "
        "outcome and reflection — as if the caller had heard the whole sentence"
    )


@pytest.mark.parametrize("make_leg", LEGS, ids=LEG_IDS)
async def test_parity_a_swap_drops_the_outgoing_assistants_tail_on_both_legs(make_leg):
    leg = make_leg()
    leg.h.turn.begin_response("outgoing-item")
    leg.h._cp_prewarm_tools = AsyncMock()

    await leg.h._cp_supersede_playback()

    assert leg.h.turn.is_audio_dropped("outgoing-item") is True, (
        "on web only stop_playback was sent, which clears what is QUEUED — deltas of the superseded "
        "response kept arriving and playing, so the outgoing assistant talked over its own handoff"
    )
