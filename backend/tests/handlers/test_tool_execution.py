from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select

from src.enums.campaign import ScheduleTypeEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum, SpeakerEnum
from src.handlers.call_helpers.state import HangupMode
from src.models.call import Call as CallModel
from src.utils.time_utils import utcnow


async def test_tool_string_args_parsed_as_json(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": '{"summary": "done"}', "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once()


async def test_tool_empty_string_args_default_to_empty_dict(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": "", "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once()


async def test_tool_invalid_json_args_default_to_empty_dict(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": "not json", "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once()  # still processes


async def test_tool_dict_args_used_directly(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": {"summary": "bye"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once()


async def test_tool_name_extracted_from_function_key(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"function": {"name": "end_call"}, "arguments": None, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once()


async def test_end_call_requests_graceful_hangup(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": {"summary": "Customer is happy"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once_with(mode=HangupMode.GRACEFUL)


async def test_end_call_without_arguments(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.request_hangup.assert_called_once()


async def test_end_call_logs_tool_call_message(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "end_call", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.update_call_messages.assert_called_once()
    message = handler.update_call_messages.call_args[0][0]
    assert message.speaker == SpeakerEnum.TOOL_CALL


async def test_transfer_calls_telephony_control(call_tools_executor):
    executor, handler = call_tools_executor(forward_phone="+7930123456")

    item = {"name": "transfer_call", "arguments": {}, "call_id": "c1"}
    await executor.handle_tool_call(item)

    handler.telephony_control.transfer_call.assert_called_once_with("CA_test", "+7930123456")


async def test_transfer_no_forward_number_logs_failure(call_tools_executor):
    executor, handler = call_tools_executor(forward_phone=None)
    item = {"name": "transfer_call", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    assert handler.update_call_messages.call_count >= 1
    calls = handler.update_call_messages.call_args_list
    last_msg = calls[-1][0][0]
    assert "ошибка перевода" in last_msg.content.lower() or "переадресации" in last_msg.content.lower()


async def test_transfer_ignores_phone_number_in_args(call_tools_executor):
    executor, handler = call_tools_executor(forward_phone="+7930123456")
    item = {"name": "transfer_call", "arguments": {"phone_number": "+1-evil-number"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    message = handler.update_call_messages.call_args_list[1][0][0]
    assert "+7930123456" in message.content


async def test_valid_dtmf_sent(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "send_dtmf", "arguments": {"digits": "123#"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.telephony_control.send_dtmf.assert_called_once_with("CA_test", "123#")


async def test_invalid_dtmf_chars_rejected(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "send_dtmf", "arguments": {"digits": "12A3"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.telephony_control.send_dtmf.assert_not_called()


async def test_dtmf_missing_digits_is_noop(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {"name": "send_dtmf", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    assert handler.update_call_messages.call_count == 1


async def test_sms_sent_successfully(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.telephony_control.send_sms = AsyncMock(return_value="SM123")
    item = {"name": "send_sms", "arguments": {"message": "Hello!"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.telephony_control.send_sms.assert_called_once_with("+792222222222", "+791111111111", "Hello!")


async def test_sms_tracks_sid_on_call(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.telephony_control.send_sms = AsyncMock(return_value="SM456")
    item = {"name": "send_sms", "arguments": {"message": "Hi!"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    assert handler.call.sms_sids == ["SM456"]


async def test_sms_appends_sid_to_existing(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.telephony_control.send_sms = AsyncMock(return_value="SM789")
    handler.call.sms_sids = ["SM111"]
    item = {"name": "send_sms", "arguments": {"message": "Follow-up"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    assert handler.call.sms_sids == ["SM111", "SM789"]


async def test_sms_no_recipient_fails(call_tools_executor):
    executor, handler = call_tools_executor(called_number=None)
    item = {"name": "send_sms", "arguments": {"message": "Hello!"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    fail_msgs = [m for m in msgs if "ошибка отправки sms" in m.content.lower()]
    assert len(fail_msgs) >= 1
    assert "получателя" in fail_msgs[0].content.lower()


async def test_sms_no_from_number_fails(call_tools_executor):
    executor, handler = call_tools_executor(outgoing_number=None)
    item = {"name": "send_sms", "arguments": {"message": "Hello!"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    fail_msgs = [m for m in msgs if "ошибка отправки sms" in m.content.lower()]
    assert len(fail_msgs) >= 1


async def test_custom_tool_not_configured(call_tools_executor):
    executor, handler = call_tools_executor()
    mock_dispatcher = MagicMock()
    mock_dispatcher.execute_custom_tool = AsyncMock(return_value=None)
    mock_dispatcher.execute_integration_tool = AsyncMock(return_value=None)
    mock_dispatcher.build_tools = AsyncMock(return_value=[])
    executor.dispatcher = mock_dispatcher

    item = {"name": "my_custom_tool", "arguments": {"foo": "bar"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.provider_ws.send.assert_called()


async def test_custom_tool_successful_execution(call_tools_executor):
    executor, handler = call_tools_executor()
    mock_dispatcher = MagicMock()
    result = MagicMock(success=True, output='{"result": "ok"}', error=None, latency_ms=150.0)
    mock_dispatcher.execute_custom_tool = AsyncMock(return_value=result)
    mock_dispatcher.execute_integration_tool = AsyncMock(return_value=None)
    executor.dispatcher = mock_dispatcher

    item = {"name": "lookup_order", "arguments": {"order_id": "123"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    assert any("result" in m.content.lower() or "ok" in m.content.lower() for m in msgs)


async def test_exception_in_tool_call_does_not_propagate(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.update_call_messages.side_effect = RuntimeError("boom")

    item = {"name": "end_call", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)


async def test_transfer_no_call_sid_logs_error(call_tools_executor):
    executor, handler = call_tools_executor(forward_phone="+7930123456")
    handler.call.call_sid = None

    item = {"name": "transfer_call", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.telephony_control.transfer_call.assert_not_called()


async def test_transfer_telephony_error_sends_failure_message(call_tools_executor):
    executor, handler = call_tools_executor(forward_phone="+7930123456")
    handler.telephony_control.transfer_call = AsyncMock(side_effect=Exception("Telephony down"))

    item = {"name": "transfer_call", "arguments": {}, "call_id": "c1"}
    await executor.handle_tool_call(item)

    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    fail_msgs = [m for m in msgs if "ошибка перевода" in m.content.lower()]
    assert len(fail_msgs) >= 1


async def test_dtmf_no_call_sid_logs_error(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.call.call_sid = None

    item = {"name": "send_dtmf", "arguments": {"digits": "123"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    handler.telephony_control.send_dtmf.assert_not_called()


async def test_dtmf_telephony_error_sends_failure_message(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.telephony_control.send_dtmf = AsyncMock(side_effect=Exception("Telephony down"))

    item = {"name": "send_dtmf", "arguments": {"digits": "123"}, "call_id": "c1"}
    await executor.handle_tool_call(item)

    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    fail_msgs = [m for m in msgs if "ошибка отправки dtmf" in m.content.lower()]
    assert len(fail_msgs) >= 1


async def test_sms_telephony_error_sends_failure_message(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.telephony_control.send_sms = AsyncMock(side_effect=Exception("Telephony down"))

    item = {"name": "send_sms", "arguments": {"message": "Hello!"}, "call_id": "c1"}
    await executor.handle_tool_call(item)

    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    fail_msgs = [m for m in msgs if "ошибка отправки sms" in m.content.lower()]
    assert len(fail_msgs) >= 1


async def test_send_tool_response_no_websocket_is_noop(call_tools_executor):
    executor, handler = call_tools_executor()
    handler.provider_ws = None

    await executor._send_tool_response("c1", "test_tool", "result")
    # Should not raise, just return silently.


async def test_send_tool_response_no_call_id_is_noop(call_tools_executor):
    executor, handler = call_tools_executor()

    await executor._send_tool_response(None, "test_tool", "result")

    handler.provider_ws.send.assert_not_called()


async def test_integration_tool_logs_result_and_sends_response(call_tools_executor):
    executor, handler = call_tools_executor()

    mock_dispatcher = MagicMock()
    mock_dispatcher.execute_integration_tool = AsyncMock(return_value="Услуги: id=42 • Стрижка • от 1500 ₽")
    mock_dispatcher.execute_custom_tool = AsyncMock(return_value=None)
    mock_dispatcher.build_tools = AsyncMock(return_value=[])
    executor.dispatcher = mock_dispatcher

    item = {"name": "yclients_search_services", "arguments": {"query": "стрижка"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    mock_dispatcher.execute_integration_tool.assert_called_once_with("yclients_search_services", {"query": "стрижка"})
    # Custom-tool path must NOT fire for integration tools.
    mock_dispatcher.execute_custom_tool.assert_not_called()
    # Tool call + tool result messages both logged.
    msgs = [c[0][0] for c in handler.update_call_messages.call_args_list]
    assert any("Услуги" in m.content for m in msgs)
    # Response was sent back over the provider websocket.
    handler.provider_ws.send.assert_called()


async def test_integration_tool_none_output_falls_through_to_custom(call_tools_executor):
    executor, _handler = call_tools_executor()

    mock_dispatcher = MagicMock()
    mock_dispatcher.execute_integration_tool = AsyncMock(return_value=None)
    mock_dispatcher.execute_custom_tool = AsyncMock(return_value=None)
    mock_dispatcher.build_tools = AsyncMock(return_value=[])
    executor.dispatcher = mock_dispatcher

    item = {"name": "my_custom_tool", "arguments": {}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    mock_dispatcher.execute_integration_tool.assert_called_once()
    mock_dispatcher.execute_custom_tool.assert_called_once()


async def test_search_knowledge_dispatches_to_tool_dispatcher(call_tools_executor):
    executor, handler = call_tools_executor()

    mock_dispatcher = MagicMock()
    mock_dispatcher.search_knowledge = AsyncMock(
        return_value=("Knowledge result", {"tool": "search_knowledge", "total_ms": 50.0})
    )
    mock_dispatcher.build_tools = AsyncMock(return_value=[])
    executor.dispatcher = mock_dispatcher

    item = {"name": "search_knowledge", "arguments": {"query": "test query"}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    mock_dispatcher.search_knowledge.assert_called_once_with("test query")
    handler.provider_ws.send.assert_called()


# send_notification_email — in-call tool that queues an async email delivery.
# Handler itself is non-blocking; it just dispatches to taskiq and returns
# a speakable confirmation to the AI. Full email delivery is exercised in the
# send_notification_email_task tests.
async def test_send_notification_email_queues_task(call_tools_executor):
    executor, _ = call_tools_executor()
    item = {
        "name": "send_notification_email",
        "arguments": {"to": "client@example.com", "subject": "Подтверждение", "body": "Детали записи"},
        "call_id": "c1",
    }

    with patch("src.taskiq.tasks.email.send_notification_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        await executor.handle_tool_call(item)

    mock_task.kiq.assert_called_once_with("client@example.com", "Подтверждение", "Детали записи")


async def test_send_notification_email_missing_fields_skips(call_tools_executor):
    executor, _ = call_tools_executor()
    item = {
        "name": "send_notification_email",
        "arguments": {"to": "client@example.com", "subject": "Hi"},  # body missing
        "call_id": "c1",
    }

    with patch("src.taskiq.tasks.email.send_notification_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        await executor.handle_tool_call(item)

    mock_task.kiq.assert_not_called()


async def test_send_notification_email_logs_tool_call_and_result_messages(call_tools_executor):
    executor, handler = call_tools_executor()
    item = {
        "name": "send_notification_email",
        "arguments": {"to": "client@example.com", "subject": "Hi", "body": "Hello"},
        "call_id": "c1",
    }

    with patch("src.taskiq.tasks.email.send_notification_email_task") as mock_task:
        mock_task.kiq = AsyncMock()
        await executor.handle_tool_call(item)

    # Two transcript messages: the tool-call record (what the AI invoked) + the
    # tool-result record (what the tool returned, so operators can see it in
    # the transcript without inspecting the realtime stream).
    messages = [c[0][0] for c in handler.update_call_messages.call_args_list]
    speakers = [m.speaker for m in messages]
    assert SpeakerEnum.TOOL_CALL in speakers
    # The result message encodes the confirmation string that went to the AI.
    contents = "\n".join(m.content for m in messages)
    assert "client@example.com" in contents


# schedule_callback — in-call tool that creates a real scheduled Call row.
# Uses the test database via db_context (async_session_maker is monkeypatched
# to the test session), so we assert against real DB state.
async def test_schedule_callback_creates_scheduled_call(call_tools_executor, db_session, create_call, test_user):
    parent_call = await create_call(owner=test_user, direction=CallDirectionEnum.OUTGOING)
    await db_session.commit()

    executor, _ = call_tools_executor(workspace_id=test_user.workspace_id)
    executor.handler.call = parent_call  # swap MagicMock for real ORM row

    future = (utcnow() + timedelta(hours=2)).replace(microsecond=0).isoformat()
    item = {
        "name": "schedule_callback",
        "arguments": {"datetime": future, "notes": "follow up on pricing"},
        "call_id": "c1",
    }

    await executor.handle_tool_call(item)

    result = await db_session.execute(select(CallModel).where(CallModel.parent_call_id == parent_call.id))
    callback = result.scalar_one()
    assert callback.status == CallStatusEnum.SCHEDULED
    assert callback.schedule_type == ScheduleTypeEnum.SCHEDULED
    assert callback.direction == CallDirectionEnum.OUTGOING
    assert callback.retry_count == 0
    assert callback.scheduled_at.isoformat().startswith(future.split("+")[0].split(".")[0])
    # Notes are propagated via call_variables so the scheduled assistant has
    # context on why the callback was requested.
    assert (callback.call_variables or {}).get("callback_notes") == "follow up on pricing"


async def test_schedule_callback_swaps_numbers_for_inbound_parent(
    call_tools_executor, db_session, create_call, test_user
):
    # For inbound calls, the callback should dial back the original caller.
    parent_call = await create_call(
        owner=test_user,
        direction=CallDirectionEnum.INCOMING,
        called_number="+70000000001",  # our number
        outgoing_number="+70000000002",  # the caller
    )
    await db_session.commit()

    executor, _ = call_tools_executor(workspace_id=test_user.workspace_id)
    executor.handler.call = parent_call

    future = (utcnow() + timedelta(hours=1)).replace(microsecond=0).isoformat()
    item = {"name": "schedule_callback", "arguments": {"datetime": future}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    result = await db_session.execute(select(CallModel).where(CallModel.parent_call_id == parent_call.id))
    callback = result.scalar_one()
    # Direction-swap: original caller becomes callee on the follow-up outbound.
    assert callback.called_number == "+70000000002"
    assert callback.outgoing_number == "+70000000001"


async def test_schedule_callback_rejects_past_datetime(call_tools_executor, db_session, create_call, test_user):
    parent_call = await create_call(owner=test_user)
    await db_session.commit()

    executor, _ = call_tools_executor(workspace_id=test_user.workspace_id)
    executor.handler.call = parent_call

    past = (utcnow() - timedelta(hours=1)).isoformat()
    item = {"name": "schedule_callback", "arguments": {"datetime": past}, "call_id": "c1"}

    await executor.handle_tool_call(item)

    result = await db_session.execute(select(CallModel).where(CallModel.parent_call_id == parent_call.id))
    assert result.scalar_one_or_none() is None


async def test_schedule_callback_rejects_invalid_format(call_tools_executor, db_session, create_call, test_user):
    parent_call = await create_call(owner=test_user)
    await db_session.commit()

    executor, _ = call_tools_executor(workspace_id=test_user.workspace_id)
    executor.handler.call = parent_call

    item = {
        "name": "schedule_callback",
        "arguments": {"datetime": "next Tuesday at 3pm"},  # not ISO 8601
        "call_id": "c1",
    }

    await executor.handle_tool_call(item)

    result = await db_session.execute(select(CallModel).where(CallModel.parent_call_id == parent_call.id))
    assert result.scalar_one_or_none() is None
