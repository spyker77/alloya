from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

from src.enums.telephony import CallStatusEnum
from src.taskiq.tasks.call import process_call_task


async def test_process_call_task_success(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()  # provider defaults to TWILIO — exercises the Twilio origination path
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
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


async def test_process_call_task_twilio_error(db_session, create_call, create_phone_number, clean_global_rate_limit):
    phone = await create_phone_number()  # provider defaults to TWILIO
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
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
    call = await create_call(status=CallStatusEnum.QUEUED, outgoing_number="+14155551111", phone_number_id=phone.id)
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


async def test_process_call_task_twilio_error_with_db_failure(
    db_session,
    create_call,
    create_phone_number,
    caplog,
    clean_global_rate_limit,
):
    phone = await create_phone_number()  # provider defaults to TWILIO
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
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


async def test_process_call_task_blocked_when_billing_inactive(
    db_session,
    test_user,
    create_call,
    create_phone_number,
    clean_global_rate_limit,
):
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await db_session.commit()

    with (
        patch(
            "src.taskiq.tasks.call.can_workspace_make_calls",
            AsyncMock(return_value=(False, "no active subscription")),
        ),
        patch("src.taskiq.tasks.call.get_twilio_client") as mock_twilio,
    ):
        result = await process_call_task(str(call.id))

    assert result["status"] == CallStatusEnum.CANCELLED
    mock_twilio.assert_not_called()  # never reached the carrier dial
    await db_session.refresh(call)
    assert call.status == CallStatusEnum.CANCELLED


async def test_process_call_task_test_call_skips_billing_gate(
    db_session,
    test_user,
    create_call,
    clean_global_rate_limit,
):
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=None)
    await db_session.commit()

    with patch("src.taskiq.tasks.call.can_workspace_make_calls", AsyncMock()) as mock_gate:
        await process_call_task(str(call.id))

    mock_gate.assert_not_called()  # exempt — gate skipped entirely
    await db_session.refresh(call)
    assert call.status != CallStatusEnum.CANCELLED  # never billing-blocked
