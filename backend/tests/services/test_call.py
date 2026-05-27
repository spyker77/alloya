from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from src.enums.common import LanguageEnum
from src.enums.telephony import (
    AMDActionEnum,
    AnsweredByEnum,
    CallDirectionEnum,
    CallSessionStatusEnum,
    CallStatusEnum,
    EndCallReasonEnum,
    InboundCallErrorEnum,
    PhoneNumberStatusEnum,
    SentimentEnum,
    VoicemailActionEnum,
)
from src.services.call import CallService
from src.services.call_session import STALE_THRESHOLD_SECONDS
from src.utils.time_utils import utcnow


async def test_get_call_by_id(test_call, db_session):
    call_service = CallService(db_session)
    await db_session.commit()

    result = await call_service.get_call_by_id(test_call.id)

    assert result is not None
    assert result.id == test_call.id


async def test_get_call_by_id_not_found(db_session):
    call_service = CallService(db_session)
    result = await call_service.get_call_by_id(uuid4())

    assert result is None


async def test_get_call_for_workspace(test_call, test_user, db_session):
    call_service = CallService(db_session)
    await db_session.commit()

    result = await call_service.get_call_for_workspace(test_call.id, test_user.workspace_id)

    assert result is not None
    assert result.id == test_call.id


async def test_get_call_for_workspace_wrong_user(test_call, create_test_user, db_session):
    call_service = CallService(db_session)
    await db_session.commit()
    other_user = await create_test_user()

    result = await call_service.get_call_for_workspace(test_call.id, other_user.workspace_id)

    assert result is None


async def test_list_calls_by_workspace(test_user, create_call, db_session):
    call_service = CallService(db_session)
    for _ in range(3):
        await create_call()
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, page_size=100)

    assert total == 3
    assert len(calls) == 3


async def test_list_calls_for_workspace_pagination(test_user, create_call, db_session):
    call_service = CallService(db_session)
    for _ in range(5):
        await create_call()
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, page=1, page_size=2)
    calls_page2, _ = await call_service.list_calls_for_workspace(test_user.workspace_id, page=2, page_size=2)

    assert len(calls) == 2
    assert total == 5
    assert len(calls_page2) == 2


async def test_list_calls_filter_by_search(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(called_number="+1111111111")
    await create_call(called_number="+2222222222")
    await create_call(called_number="+1111333333")
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, search="1111")

    assert total == 2
    assert all("1111" in c.called_number for c in calls)


async def test_list_calls_filter_by_status(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(status=CallStatusEnum.COMPLETED)
    await create_call(status=CallStatusEnum.ERROR)
    await create_call(status=CallStatusEnum.COMPLETED)
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, status=CallStatusEnum.COMPLETED)

    assert total == 2
    assert all(c.status == CallStatusEnum.COMPLETED for c in calls)


async def test_list_calls_filter_by_direction(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(direction=CallDirectionEnum.OUTGOING)
    await create_call(direction=CallDirectionEnum.INCOMING)
    await create_call(direction=CallDirectionEnum.OUTGOING)
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(
        test_user.workspace_id,
        direction=CallDirectionEnum.INCOMING,
    )

    assert total == 1
    assert calls[0].direction == CallDirectionEnum.INCOMING


async def test_list_calls_filter_by_sentiment(test_user, create_call, db_session):
    call_service = CallService(db_session)
    await create_call(sentiment=SentimentEnum.POSITIVE)
    await create_call(sentiment=SentimentEnum.NEGATIVE)
    await create_call(sentiment=SentimentEnum.NEGATIVE)
    await create_call(sentiment=None)
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(
        test_user.workspace_id,
        sentiment=SentimentEnum.NEGATIVE,
    )

    assert total == 2
    assert all(c.sentiment == SentimentEnum.NEGATIVE for c in calls)


async def test_list_calls_filter_by_assistant_id(test_user, create_call, create_assistant, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_call(assistant_id=assistant.id)
    await create_call(assistant_id=assistant.id)
    await create_call()  # no assistant_id override, defaults to None
    await db_session.commit()

    calls, total = await call_service.list_calls_for_workspace(test_user.workspace_id, assistant_id=assistant.id)

    assert total == 2
    assert all(c.assistant_id == assistant.id for c in calls)


async def test_get_queue_stats(create_call, test_user, db_session):
    call_service = CallService(db_session)
    await create_call(status=CallStatusEnum.QUEUED)
    await create_call(status=CallStatusEnum.PROCESSING)
    await create_call(status=CallStatusEnum.COMPLETED)
    await create_call(status=CallStatusEnum.COMPLETED)
    await create_call(status=CallStatusEnum.ERROR)
    await db_session.commit()

    stats = await call_service.get_queue_stats(test_user.workspace_id)

    assert stats.total_calls == 5
    assert stats.queued == 1
    assert stats.processing == 1
    assert stats.completed == 2
    assert stats.error == 1


async def test_get_queue_stats_isolates_workspaces(create_call, test_user, create_test_user, db_session):
    call_service = CallService(db_session)
    other = await create_test_user()
    await create_call(status=CallStatusEnum.PROCESSING, workspace_id=other.workspace_id)
    await create_call(status=CallStatusEnum.PROCESSING, workspace_id=other.workspace_id)
    await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()

    stats = await call_service.get_queue_stats(test_user.workspace_id)
    assert stats.total_calls == 1
    assert stats.queued == 1
    assert stats.processing == 0
    assert stats.active_calls == []


async def test_create_outbound_call(create_assistant, assistant_config_factory, create_phone_number, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    assistant_config = assistant_config_factory()
    phone = await create_phone_number(phone_number="+1555000111")

    call = await call_service.create_outbound_call(
        called_number="+1234567890",
        outgoing_number="+1555000111",
        assistant_id=assistant.id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
    )
    await db_session.commit()

    assert call.id is not None
    assert call.assistant_id == assistant.id
    assert call.called_number == "+1234567890"
    assert call.outgoing_number == "+1555000111"
    assert call.phone_number_id == phone.id
    assert call.direction == CallDirectionEnum.OUTGOING
    assert call.status == CallStatusEnum.QUEUED


async def test_create_incoming_call(
    create_assistant,
    create_phone_number,
    assistant_config_factory,
    test_user,
    db_session,
):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    assistant_config = assistant_config_factory()
    phone = await create_phone_number(phone_number="+1234567890")

    call = await call_service.create_incoming_call(
        called_number="+1234567890",
        calling_number="+0987654321",
        call_sid="CA_TEST_INCOMING",
        assistant_id=assistant.id,
        assistant_config=assistant_config,
        phone_number_id=phone.id,
    )
    await db_session.commit()

    assert call.id is not None
    assert call.call_sid == "CA_TEST_INCOMING"
    assert call.direction == CallDirectionEnum.INCOMING
    assert call.status == CallStatusEnum.PROCESSING
    assert call.assistant_id == assistant.id
    assert call.phone_number_id == phone.id


async def test_load_assistant_config_with_assistant(create_assistant, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant(
        language=LanguageEnum.RU,
        voice="coral",
        first_message="Hello!",
        first_message_mode="assistant-speaks-first",
        voicemail_detection=True,
        voicemail_action="hangup",
        voicemail_message="Please leave a message",
        max_duration_seconds=600,
        forward_phone_number="+1234567890",
        enabled_builtin_tools=["transfer", "sms"],
        role_type="sales_agent",
        transcript_email_recipients=["admin@example.com"],
    )
    await db_session.commit()

    config = await call_service.load_assistant_config(assistant.id, test_user.workspace_id)

    assert config is not None
    assert config.workspace_id == test_user.workspace_id
    assert config.name == assistant.name
    assert config.voice == "coral"
    assert config.language == "ru"
    assert config.first_message == "Hello!"
    assert config.first_message_mode == "assistant-speaks-first"
    assert config.voicemail_detection is True
    assert config.voicemail_action == "hangup"
    assert config.voicemail_message == "Please leave a message"
    assert config.max_duration_seconds == 600
    assert config.forward_phone_number == "+1234567890"
    assert config.enabled_builtin_tools == ["transfer", "sms"]
    assert config.role_type == "sales_agent"
    assert config.transcript_email_recipients == ["admin@example.com"]


async def test_load_assistant_config_nonexistent_assistant(db_session, test_user):
    call_service = CallService(db_session)
    result = await call_service.load_assistant_config(uuid4(), test_user.workspace_id)

    assert result is None


async def test_get_call_by_sid(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(call_sid="CA_TEST_SID_123")
    await db_session.commit()

    result = await call_service.get_call_by_sid("CA_TEST_SID_123")

    assert result is not None
    assert result.id == call.id


async def test_get_call_by_sid_not_found(db_session):
    call_service = CallService(db_session)
    result = await call_service.get_call_by_sid("CA_UNKNOWN")
    assert result is None


async def test_get_call_by_sid_for_workspace(create_call, test_user, db_session):
    call_service = CallService(db_session)
    call = await create_call(call_sid="CA_WORKSPACE_SID")
    await db_session.commit()

    result = await call_service.get_call_by_sid_for_workspace("CA_WORKSPACE_SID", test_user.workspace_id)

    assert result is not None
    assert result.id == call.id


async def test_get_call_by_sid_for_workspace_wrong_workspace(create_call, create_test_user, db_session):
    call_service = CallService(db_session)
    await create_call(call_sid="CA_OTHER_WORKSPACE")
    await db_session.commit()
    other_user = await create_test_user()

    result = await call_service.get_call_by_sid_for_workspace("CA_OTHER_WORKSPACE", other_user.workspace_id)

    assert result is None


async def test_hangup_call_success(create_call, db_session):
    call_service = CallService(db_session)
    mock_client = MagicMock()
    mock_client.calls.return_value.update_async = AsyncMock()

    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_HANGUP_TEST")
    await db_session.commit()

    with patch("src.services.call.get_twilio_client", return_value=mock_client):
        result = await call_service.hangup_call(call)

    assert result.status == CallStatusEnum.COMPLETED
    assert result.twilio_terminated is True
    mock_client.calls.assert_called_with("CA_HANGUP_TEST")


async def test_hangup_call_twilio_failure(create_call, db_session):
    call_service = CallService(db_session)
    mock_client = MagicMock()
    mock_client.calls.return_value.update_async = AsyncMock(side_effect=Exception("Twilio error"))

    call = await create_call(status=CallStatusEnum.PROCESSING, call_sid="CA_HANGUP_FAIL")
    await db_session.commit()

    with patch("src.services.call.get_twilio_client", return_value=mock_client):
        result = await call_service.hangup_call(call)

    # Should still mark as completed locally.
    assert result.status == CallStatusEnum.COMPLETED
    assert result.twilio_terminated is False


async def test_handle_status_callback_completed(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "completed", "120")

    assert result.processed is True
    assert result.previous_status == CallStatusEnum.PROCESSING
    assert result.new_status == CallStatusEnum.COMPLETED

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.duration == 120


async def test_handle_status_callback_ends_session_outgoing(
    create_call,
    create_phone_number,
    create_call_session,
    db_session,
):
    call_service = CallService(db_session)
    phone = await create_phone_number(phone_number="+14155550100")
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        direction=CallDirectionEnum.OUTGOING,
        outgoing_number="+14155550100",
        phone_number_id=phone.id,
    )

    # Create a session to simulate slot was acquired.
    session = await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=phone.workspace_id,
        last_heartbeat_at=utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS + 5),
    )
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "completed", "60")

    assert result.processed is True

    # Verify session was ended.
    await db_session.refresh(session)
    assert session.status == CallSessionStatusEnum.ENDED


async def test_handle_status_callback_defers_when_session_active(
    create_call,
    create_phone_number,
    create_call_session,
    db_session,
):
    call_service = CallService(db_session)
    phone = await create_phone_number(phone_number="+14155550111")
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        direction=CallDirectionEnum.OUTGOING,
        outgoing_number="+14155550111",
        phone_number_id=phone.id,
    )

    # Fresh heartbeat indicates an active handler should finalize the call.
    session = await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=phone.workspace_id,
        last_heartbeat_at=utcnow(),
    )
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "completed", "60")

    assert result.processed is False
    assert result.previous_status == CallStatusEnum.PROCESSING

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING

    await db_session.refresh(session)
    assert session.status == CallSessionStatusEnum.ACTIVE


async def test_handle_status_callback_ends_session_incoming(
    create_call,
    create_phone_number,
    create_call_session,
    db_session,
):
    call_service = CallService(db_session)
    phone = await create_phone_number(phone_number="+14155550101")
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        direction=CallDirectionEnum.INCOMING,
        called_number="+14155550101",
        phone_number_id=phone.id,
    )

    # Create a session to simulate slot was acquired.
    session = await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=phone.workspace_id,
        status=CallSessionStatusEnum.CONNECTING,  # still connecting when callback arrives
        last_heartbeat_at=utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS + 5),
    )
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "failed", "0")

    assert result.processed is True

    # Verify session was ended with FAILED status.
    await db_session.refresh(session)
    assert session.status == CallSessionStatusEnum.FAILED


async def test_handle_status_callback_resilient_to_release_errors(create_call, db_session):
    call_service = CallService(db_session)
    # Create call with non-existent phone number - release will fail silently.
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        direction=CallDirectionEnum.OUTGOING,
        outgoing_number="+19999999999",
    )
    await db_session.commit()

    # Should NOT raise - error should be logged but not propagated.
    result = await call_service.handle_status_callback(call, "completed", "60")

    assert result.processed is True
    assert result.new_status == CallStatusEnum.COMPLETED

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED


async def test_handle_status_callback_failed(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "failed", "0")

    assert result.processed is True
    assert result.new_status == CallStatusEnum.ERROR

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert call.end_call_reason == EndCallReasonEnum.ERROR


async def test_handle_status_callback_already_finalized(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(status=CallStatusEnum.COMPLETED)
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "completed", "60")

    assert result.processed is False


async def test_handle_status_callback_invalid_duration(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    result = await call_service.handle_status_callback(call, "completed", "invalid")

    assert result.processed is True
    await db_session.refresh(call)
    assert call.duration == 0  # should default to 0


async def test_handle_amd_callback_human(create_call, assistant_config_factory, db_session):
    call_service = CallService(db_session)
    config = assistant_config_factory()
    call = await create_call(status=CallStatusEnum.PROCESSING, assistant_config=config.model_dump(mode="json"))
    await db_session.commit()

    result = await call_service.handle_amd_callback(call, "human")

    assert result.is_voicemail is False
    assert result.action_taken == AMDActionEnum.NONE


async def test_handle_amd_callback_machine_continue(create_call, assistant_config_factory, db_session):
    call_service = CallService(db_session)
    config = assistant_config_factory(voicemail_action=VoicemailActionEnum.CONTINUE)
    call = await create_call(status=CallStatusEnum.PROCESSING, assistant_config=config.model_dump(mode="json"))
    await db_session.commit()

    result = await call_service.handle_amd_callback(call, "machine_start")

    assert result.is_voicemail is True
    assert result.action_taken == AMDActionEnum.CONTINUE


async def test_handle_amd_callback_machine_hangup(create_call, assistant_config_factory, db_session):
    call_service = CallService(db_session)
    mock_client = MagicMock()
    mock_client.calls.return_value.update_async = AsyncMock()

    config = assistant_config_factory(voicemail_action=VoicemailActionEnum.HANGUP)
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        call_sid="CA_AMD_HANGUP",
        assistant_config=config.model_dump(mode="json"),
    )
    await db_session.commit()

    with patch("src.services.call.get_twilio_client", return_value=mock_client):
        result = await call_service.handle_amd_callback(call, "machine_start")

    assert result.is_voicemail is True
    assert result.action_taken == AMDActionEnum.HANGUP
    mock_client.calls.assert_called_with("CA_AMD_HANGUP")


async def test_handle_amd_callback_machine_leave_message(
    create_call,
    assistant_config_factory,
    db_session,
):
    call_service = CallService(db_session)
    mock_client = MagicMock()
    mock_client.calls.return_value.update_async = AsyncMock()

    config = assistant_config_factory(
        voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,
        voicemail_message="Please call back",
    )
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        call_sid="CA_AMD_MSG",
        assistant_config=config.model_dump(mode="json"),
    )
    await db_session.commit()

    with patch("src.services.call.get_twilio_client", return_value=mock_client):
        result = await call_service.handle_amd_callback(call, "machine_end_beep")

    assert result.is_voicemail is True
    assert result.action_taken == AMDActionEnum.LEFT_MESSAGE


async def test_handle_amd_callback_no_config(create_call, db_session):
    call_service = CallService(db_session)
    call = await create_call(status=CallStatusEnum.PROCESSING)
    call.assistant_config = None
    await db_session.commit()

    result = await call_service.handle_amd_callback(call, "machine_start")

    assert result.is_voicemail is True
    assert result.action_taken == AMDActionEnum.NONE


async def test_handle_amd_callback_unknown_answered_by(create_call, assistant_config_factory, db_session):
    call_service = CallService(db_session)
    config = assistant_config_factory()
    call = await create_call(status=CallStatusEnum.PROCESSING, assistant_config=config.model_dump(mode="json"))
    await db_session.commit()

    result = await call_service.handle_amd_callback(call, "unknown_value")

    assert result.is_voicemail is False
    await db_session.refresh(call)
    assert call.answered_by == AnsweredByEnum.UNKNOWN


async def test_handle_amd_callback_leave_message_failure(
    create_call,
    assistant_config_factory,
    db_session,
):
    call_service = CallService(db_session)
    mock_client = MagicMock()
    mock_client.calls.return_value.update_async = AsyncMock(side_effect=Exception("Twilio API error"))

    config = assistant_config_factory(
        voicemail_action=VoicemailActionEnum.LEAVE_MESSAGE,
        voicemail_message="Please call back",
    )
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        call_sid="CA_AMD_FAIL",
        assistant_config=config.model_dump(mode="json"),
    )
    await db_session.commit()

    with patch("src.services.call.get_twilio_client", return_value=mock_client):
        result = await call_service.handle_amd_callback(call, "machine_end_beep")

    assert result.is_voicemail is True
    assert result.action_taken == AMDActionEnum.LEAVE_MESSAGE_FAILED


async def test_process_inbound_call_success(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    phone = await create_phone_number(phone_number="+14155550200", assistant_id=assistant.id)
    await db_session.commit()

    result = await call_service.process_inbound_call(
        called_number="+14155550200",
        calling_number="+19998887777",
        call_sid="CA_INBOUND_SLOT_TEST",
    )

    assert result.success is True
    assert result.call is not None
    assert result.call.phone_number_id == phone.id


async def test_process_inbound_call_unknown_number(db_session):
    call_service = CallService(db_session)
    result = await call_service.process_inbound_call(
        called_number="+19999999999",
        calling_number="+19998887777",
        call_sid="CA_UNKNOWN_NUMBER",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.UNKNOWN_NUMBER


async def test_process_inbound_call_inactive_number(create_assistant, create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    assistant = await create_assistant()
    await create_phone_number(
        phone_number="+14155550202",
        assistant_id=assistant.id,
        status=PhoneNumberStatusEnum.RELEASED,
    )
    await db_session.commit()

    result = await call_service.process_inbound_call(
        called_number="+14155550202",
        calling_number="+19998887777",
        call_sid="CA_INACTIVE_NUMBER",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.INACTIVE_NUMBER


async def test_process_inbound_call_no_assistant(create_phone_number, test_user, db_session):
    call_service = CallService(db_session)
    await create_phone_number(phone_number="+14155550203", assistant_id=None)
    await db_session.commit()

    result = await call_service.process_inbound_call(
        called_number="+14155550203",
        calling_number="+19998887777",
        call_sid="CA_NO_ASSISTANT",
    )

    assert result.success is False
    assert result.error_code == InboundCallErrorEnum.NO_ASSISTANT
