from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, EndCallReasonEnum
from src.models.call_session import CallSession
from src.services.call_session import STALE_THRESHOLD_SECONDS, CallSessionService
from src.utils.time_utils import utcnow


async def test_acquire_slot_creates_connecting_session(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await db_session.commit()

    session = await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    assert session is not None
    assert session.call_id == call.id
    assert session.phone_number_id == phone.id
    assert session.workspace_id == test_user.workspace_id
    assert session.status == CallSessionStatusEnum.CONNECTING
    assert session.handler_id is not None


async def test_activate_session_changes_status_to_active(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.QUEUED, phone_number_id=phone.id)
    await db_session.commit()

    # First acquire the slot.
    await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    # Then activate it.
    session = await session_service.activate_session(call.id)

    assert session is not None
    assert session.status == CallSessionStatusEnum.ACTIVE


async def test_activate_session_returns_none_if_no_connecting_session(db_session):
    session_service = CallSessionService(db_session)
    result = await session_service.activate_session(uuid4())

    assert result is None


async def test_heartbeat_updates_timestamp(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

    await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    # Send heartbeat (returns True if session was found and updated).
    result = await session_service.heartbeat(call.id)

    assert result is True

    # Verify session still exists and is active.
    updated_session = await session_service.get_active_session_for_call(call.id)
    assert updated_session is not None
    assert updated_session.last_heartbeat_at is not None


async def test_heartbeat_returns_false_for_unknown_call(db_session):
    session_service = CallSessionService(db_session)
    result = await session_service.heartbeat(uuid4())

    assert result is False


async def test_end_session_sets_ended_status(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

    await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    session = await session_service.end_session(call_id=call.id, disconnect_reason=EndCallReasonEnum.USER_HANGUP)

    assert session is not None
    assert session.status == CallSessionStatusEnum.ENDED
    assert session.disconnect_reason == EndCallReasonEnum.USER_HANGUP
    assert session.ended_at is not None


async def test_end_session_with_failed_flag_sets_failed_status(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

    await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    session = await session_service.end_session(
        call_id=call.id,
        disconnect_reason=EndCallReasonEnum.ERROR,
        failed=True,
    )

    assert session is not None
    assert session.status == CallSessionStatusEnum.FAILED


async def test_end_session_returns_none_for_unknown_call(db_session):
    session_service = CallSessionService(db_session)
    result = await session_service.end_session(uuid4())

    assert result is None


async def test_get_active_sessions_for_workspace(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()

    # Create two calls with sessions.
    call1 = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    call2 = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)

    await session_service.acquire_slot(
        call_id=call1.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )
    await session_service.acquire_slot(
        call_id=call2.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )
    await db_session.commit()

    sessions = await session_service.get_active_sessions_for_workspace(test_user.workspace_id)

    assert len(sessions) == 2


async def test_cleanup_stale_sessions(create_call, create_phone_number, create_call_session, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

    # Create a session with old heartbeat.
    session = await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS + 10),
    )
    await db_session.commit()
    session_id = session.id

    stale_count = await session_service.cleanup_stale_sessions()

    assert stale_count == 1

    # Re-query the session to verify it was marked stale.
    result = await db_session.execute(select(CallSession).where(CallSession.id == session_id))
    updated_session = result.scalar_one()
    assert updated_session.status == CallSessionStatusEnum.STALE
    assert updated_session.disconnect_reason == EndCallReasonEnum.HEARTBEAT_TIMEOUT


async def test_cleanup_stale_sessions_ignores_recent_heartbeats(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

    # Create a session with recent heartbeat.
    session = await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow(),  # recent heartbeat
    )
    await db_session.commit()
    session_id = session.id

    stale_count = await session_service.cleanup_stale_sessions()

    assert stale_count == 0

    # Re-query the session to verify it's still active.
    result = await db_session.execute(select(CallSession).where(CallSession.id == session_id))
    updated_session = result.scalar_one()
    assert updated_session.status == CallSessionStatusEnum.ACTIVE


async def test_get_all_active_sessions_with_call_data(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id, called_number="+1234567890")
    await db_session.commit()

    await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    sessions_data = await session_service.get_all_active_sessions_with_call_data(test_user.workspace_id)

    assert len(sessions_data) == 1
    assert sessions_data[0]["call_id"] == str(call.id)
    assert sessions_data[0]["called_number"] == "+1234567890"
    assert sessions_data[0]["status"] == CallSessionStatusEnum.CONNECTING.value
