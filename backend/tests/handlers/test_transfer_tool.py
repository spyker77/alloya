from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from src.enums.assistant import BuiltinToolEnum
from src.enums.telephony import CallDirectionEnum, MessageKindEnum
from src.handlers.call_helpers.constants import LIMITS, TIMEOUTS
from src.handlers.call_helpers.lines import TRANSFER_NO_ANSWER_LINE, TRANSFER_UNAVAILABLE_LINE, spoken_line
from src.handlers.call_helpers.telephony.livekit_control import TRANSFER_RING_TIMEOUT, LiveKitControlClient
from src.handlers.call_helpers.tool_dispatch import ToolContext, ToolDispatcher
from src.handlers.call_helpers.tools import CallToolsExecutor
from src.schemas.call import TeammateRef


def _dispatcher(config):
    return ToolDispatcher(ctx=ToolContext(assistant_config=config, assistant_id=uuid4(), session_id="s"), transcript=[])


async def test_team_gets_no_control_tools(assistant_config_factory):
    config = assistant_config_factory(
        teammates=[TeammateRef(assistant_id=uuid4(), name="Designer", description="d")],
        enabled_builtin_tools=[BuiltinToolEnum.TRANSFER],
    )
    tools = await _dispatcher(config).build_tools()
    names = {t.get("name") for t in tools}
    assert "transfer_to_assistant" not in names
    assert "end_call" not in names
    assert "transfer_to_human" not in names


async def test_non_team_gets_no_control_flow_tools(assistant_config_factory):
    config = assistant_config_factory(teammates=[])
    tools = await _dispatcher(config).build_tools()
    names = {t.get("name") for t in tools}
    assert "end_call" not in names
    assert "transfer_to_assistant" not in names


async def test_transfer_to_assistant_never_offered_in_responses_format(assistant_config_factory):
    config = assistant_config_factory(teammates=[TeammateRef(assistant_id=uuid4(), name="Designer", description="d")])
    tools = await _dispatcher(config).build_tools()
    assert not any(t.get("name") == "transfer_to_assistant" for t in tools)


def test_transfer_ring_fits_inside_the_silence_budget():
    assert TRANSFER_RING_TIMEOUT.total_seconds() < LIMITS.SILENCE_TIMEOUT
    assert TRANSFER_RING_TIMEOUT.total_seconds() < LIMITS.SILENCE_TIMEOUT - TIMEOUTS.IDLE_REENGAGE_LEAD


async def test_the_transfer_dial_waits_for_pickup_but_origination_does_not():
    seen = {}

    class _Sip:
        async def create_sip_participant(self, req):
            seen[req.participant_identity] = req

    class _Lk:
        sip = _Sip()

        async def aclose(self):
            pass

    client = LiveKitControlClient()
    client._api = lambda: _Lk()
    client.resolve_outbound_trunk_id = AsyncMock(return_value="trunk-1")

    await client.transfer_call("room-1", "+79991234567")
    await client.dial_outbound("room-2", "+79991234567", "+74950000000", "trunk-2")

    transfer = seen["transfer-+79991234567"]
    assert transfer.wait_until_answered is True
    assert transfer.ringing_timeout.seconds == TRANSFER_RING_TIMEOUT.total_seconds()
    assert seen["caller-+79991234567"].wait_until_answered is False


def _transfer_handler(call_sid: str | None, answers: bool) -> SimpleNamespace:
    return SimpleNamespace(
        call_id=uuid4(),
        call=SimpleNamespace(call_sid=call_sid),
        assistant_config=SimpleNamespace(forward_phone_number="+79991234567"),
        telephony_control=SimpleNamespace(transfer_call=AsyncMock(return_value=answers)),
        update_call_messages=AsyncMock(),
        enter_monitor_mode=AsyncMock(),
        _cp_play_reengagement=AsyncMock(),
        _cp_spoken_line=lambda kind: spoken_line(kind, CallDirectionEnum.INCOMING, "marina"),
        provider_ws=AsyncMock(),
    )


async def test_a_transfer_nobody_answers_keeps_the_caller_with_the_assistant():
    handler = _transfer_handler("room-1", answers=False)

    await CallToolsExecutor(handler).execute_transfer("+79991234567", "call-1")

    handler.enter_monitor_mode.assert_not_awaited()
    spoken = [c.args[0] for c in handler._cp_play_reengagement.await_args_list]
    assert spoken == [TRANSFER_NO_ANSWER_LINE]
    handler.provider_ws.send.assert_awaited()  # the model gets a tool result, not a WAITING_FOR_TOOL_RESULT stall

    kinds = [c.args[0].kind for c in handler.update_call_messages.await_args_list]
    assert MessageKindEnum.HANDOVER not in kinds


async def test_a_transfer_without_a_call_sid_apologises_out_loud():
    handler = _transfer_handler(None, answers=True)

    await CallToolsExecutor(handler).execute_transfer("+79991234567", "call-1")

    handler.enter_monitor_mode.assert_not_awaited()
    assert [c.args[0] for c in handler._cp_play_reengagement.await_args_list] == [TRANSFER_UNAVAILABLE_LINE]
    handler.provider_ws.send.assert_awaited()


async def test_a_transfer_crash_apologises_instead_of_dead_air():
    handler = _transfer_handler("room-1", answers=True)
    handler.telephony_control.transfer_call = AsyncMock(side_effect=RuntimeError("SIP down"))

    await CallToolsExecutor(handler).execute_transfer("+79991234567", "call-1")

    handler.enter_monitor_mode.assert_not_awaited()
    assert [c.args[0] for c in handler._cp_play_reengagement.await_args_list] == [TRANSFER_UNAVAILABLE_LINE]
    handler.provider_ws.send.assert_awaited()


async def test_a_connected_transfer_marks_the_handover_for_the_dashboard():
    handler = _transfer_handler("room-1", answers=True)

    await CallToolsExecutor(handler).execute_transfer("+79991234567", "call-1")

    handler.enter_monitor_mode.assert_awaited_once()
    written = [(c.args[0].kind, c.args[0].content) for c in handler.update_call_messages.await_args_list]
    assert (MessageKindEnum.HANDOVER, "+79991234567") in written


async def test_no_operator_is_dialled_into_a_room_the_caller_already_left():
    dialled = []

    class _Room:
        async def list_participants(self, req):
            return SimpleNamespace(participants=[])

    class _Lk:
        room = _Room()
        sip = SimpleNamespace(create_sip_participant=AsyncMock(side_effect=lambda r: dialled.append(r)))

        async def aclose(self):
            pass

    client = LiveKitControlClient()
    client._api = lambda: _Lk()
    client.resolve_outbound_trunk_id = AsyncMock(return_value="trunk-1")

    assert await client.transfer_call("room-gone", "+79991234567") is False
    assert dialled == []
