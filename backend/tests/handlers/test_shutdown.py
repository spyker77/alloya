import asyncio
from contextlib import asynccontextmanager

from src.enums.telephony import CALL_TERMINAL_STATUSES, CallSessionStatusEnum, CallStatusEnum
from src.handlers.shutdown import ShutdownManager
from src.services.call_session import HANDLER_ID
from src.utils.time_utils import utcnow


async def test_a_draining_pod_only_counts_the_calls_it_is_actually_serving(
    db_session,
    create_call,
    create_call_session,
    create_phone_number,
    test_user,
):
    number = await create_phone_number()
    mine = await create_call(status=CallStatusEnum.PROCESSING)
    theirs = await create_call(status=CallStatusEnum.PROCESSING)
    handed_off = await create_call(status=CallStatusEnum.PROCESSING)
    mine_session = await create_call_session(
        call_id=mine.id, phone_number_id=number.id, workspace_id=test_user.workspace_id, handler_id=HANDLER_ID
    )
    await create_call_session(
        call_id=theirs.id,
        phone_number_id=number.id,
        workspace_id=test_user.workspace_id,
        handler_id="999@some-other-pod",
    )
    await create_call_session(
        call_id=handed_off.id,
        phone_number_id=number.id,
        workspace_id=test_user.workspace_id,
        handler_id=HANDLER_ID,
        status=CallSessionStatusEnum.ENDED,
    )
    await create_call_session(
        call_id=handed_off.id,
        phone_number_id=number.id,
        workspace_id=test_user.workspace_id,
        handler_id="999@some-other-pod",
    )
    await db_session.commit()

    @asynccontextmanager
    async def _maker():
        yield db_session

    untracked = await create_call(status=CallStatusEnum.PROCESSING)
    await db_session.commit()

    manager = ShutdownManager(asyncio.Event(), _maker)

    assert await manager._count_active_calls() == 1
    assert untracked.id is not None

    for status in sorted(CALL_TERMINAL_STATUSES):
        mine.status = status
        mine.ended_at = utcnow()
        await db_session.commit()
        assert await manager._count_active_calls() == 1, status

    for status in (CallSessionStatusEnum.ENDED, CallSessionStatusEnum.FAILED):
        mine_session.status = status
        mine_session.ended_at = utcnow()
        await db_session.commit()
        assert await manager._count_active_calls() == 0, status


async def test_termination_is_scoped_and_survives_a_leg_that_fails(
    db_session,
    create_call,
    create_call_session,
    create_phone_number,
    test_user,
    monkeypatch,
):
    number = await create_phone_number()
    mine = await create_call(status=CallStatusEnum.PROCESSING, call_sid="room-mine")
    doomed = await create_call(status=CallStatusEnum.PROCESSING, call_sid="room-raises")
    theirs = await create_call(status=CallStatusEnum.PROCESSING, call_sid="room-theirs")
    for call, handler in ((mine, HANDLER_ID), (doomed, HANDLER_ID), (theirs, "999@other-pod")):
        await create_call_session(
            call_id=call.id,
            phone_number_id=number.id,
            workspace_id=test_user.workspace_id,
            handler_id=handler,
        )
    await db_session.commit()

    terminated: list[str] = []

    async def _terminate(call):
        if call.call_sid == "room-raises":
            raise RuntimeError("carrier refused")
        terminated.append(call.call_sid)
        return True

    monkeypatch.setattr("src.handlers.shutdown.terminate_call_leg", _terminate)

    @asynccontextmanager
    async def _maker():
        yield db_session

    count = await ShutdownManager(asyncio.Event(), _maker)._terminate_all_calls()

    assert terminated == ["room-mine"]
    assert count == 1
