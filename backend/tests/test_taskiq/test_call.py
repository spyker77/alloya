from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from src.enums.telephony import CallStatusEnum
from src.taskiq.tasks.call import process_call_task


async def test_process_call_task_success(db_session, test_user, create_call, clean_global_rate_limit):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()

    mock_twilio_call = MagicMock()
    mock_twilio_call.sid = "CA1234567890"

    with patch("src.taskiq.tasks.call.get_twilio_client") as mock_client:
        mock_client.return_value.calls.create_async = AsyncMock(return_value=mock_twilio_call)

        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.PROCESSING
    assert result["call_sid"] == "CA1234567890"

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING
    assert call.call_sid == "CA1234567890"


async def test_process_call_task_twilio_error(db_session, create_call, clean_global_rate_limit):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()

    with patch("src.taskiq.tasks.call.get_twilio_client") as mock_client:
        mock_client.return_value.calls.create_async = AsyncMock(side_effect=Exception("Twilio API error"))

        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.ERROR
    assert "Twilio API error" in result["message"]

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert "Twilio API error" in call.error


async def test_process_call_task_with_pre_acquired_slot(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    redis_client,
    clean_global_rate_limit,
):
    phone = await create_phone_number(phone_number="+14155551111")
    await db_session.commit()

    # Create a call using this phone number.
    call = await create_call(status=CallStatusEnum.QUEUED, outgoing_number="+14155551111")
    await db_session.commit()

    # Simulate pre-acquired slot (as would be done by the API endpoint).
    await redis_client.set(f"phone:{phone.id}:active_calls", "1")
    await redis_client.sadd(f"phone:{phone.id}:calls", str(call.id))

    mock_twilio_call = MagicMock()
    mock_twilio_call.sid = "CA1234567890"

    with patch("src.taskiq.tasks.call.get_twilio_client") as mock_client:
        mock_client.return_value.calls.create_async = AsyncMock(return_value=mock_twilio_call)

        result = await process_call_task(str(call.id))

    # Task should succeed using the pre-acquired slot.
    assert result["status"] == CallStatusEnum.PROCESSING
    assert result["call_sid"] == "CA1234567890"

    # Slot count should remain at 1 (slot not released since call is processing).
    active_calls = await redis_client.get(f"phone:{phone.id}:active_calls")
    assert int(active_calls) == 1


async def test_process_call_task_with_voicemail_detection(db_session, test_user, create_call, clean_global_rate_limit):
    # Create assistant config with voicemail detection enabled.
    assistant_config = {
        "workspace_id": str(test_user.workspace_id),
        "name": "Test Assistant",
        "llm_model": "gpt-realtime-1.5",
        "system_prompt": "You are helpful.",
        "raw_system_prompt": "You are helpful.",
        "language": "en",
        "tools": [],
        "voice": "alloy",
        "enabled_builtin_tools": [],
        "first_message_mode": "user-speaks-first",
        "max_duration_seconds": 300,
        "voicemail_detection": True,
        "voicemail_action": "hangup",
        "voicemail_message": None,
    }

    call = await create_call(status=CallStatusEnum.QUEUED, assistant_config=assistant_config)
    await db_session.commit()

    mock_twilio_call = MagicMock()
    mock_twilio_call.sid = "CA_AMD_TEST"

    with patch("src.taskiq.tasks.call.get_twilio_client") as mock_client:
        mock_create = AsyncMock(return_value=mock_twilio_call)
        mock_client.return_value.calls.create_async = mock_create

        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.PROCESSING
    assert result["call_sid"] == "CA_AMD_TEST"

    # Verify AMD parameters were passed to Twilio.
    call_args = mock_create.call_args
    assert call_args.kwargs["machine_detection"] == "DetectMessageEnd"
    assert call_args.kwargs["async_amd"] is True
    assert "async_amd_status_callback" in call_args.kwargs


async def test_process_call_task_twilio_error_with_db_failure(db_session, create_call, caplog, clean_global_rate_limit):
    call = await create_call(status=CallStatusEnum.QUEUED)
    await db_session.commit()
    call_id = str(call.id)

    # Track commit count - first commit (PROCESSING) succeeds, second (ERROR) fails.
    commit_count = 0
    original_commit = db_session.commit

    async def mock_commit():
        nonlocal commit_count
        commit_count += 1
        if commit_count == 1:
            # First commit (PROCESSING status) succeeds.
            await original_commit()
        else:
            # Subsequent commits fail.
            raise Exception("Database connection lost")

    with (
        patch("src.taskiq.tasks.call.get_twilio_client") as mock_client,
        patch.object(db_session, "commit", side_effect=mock_commit),
        patch("src.taskiq.tasks.call.db_context") as mock_db_context,
    ):
        mock_client.return_value.calls.create_async = AsyncMock(side_effect=Exception("Twilio API error"))

        # Mock db_context to return our instrumented db_session.
        @asynccontextmanager
        async def _fake_ctx():
            yield db_session

        mock_db_context.side_effect = lambda: _fake_ctx()

        result = await process_call_task(call_id)

    assert result["status"] == CallStatusEnum.ERROR
    assert "Twilio API error" in result["message"]

    # Verify the nested exception was logged.
    assert "Failed to update call status" in caplog.text
    assert "Database connection lost" in caplog.text
