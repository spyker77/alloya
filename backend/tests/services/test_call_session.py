import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from src.config import CONFIG
from src.enums.campaign import CampaignStatusEnum
from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum, EndCallReasonEnum
from src.infrastructure.db import async_session_maker
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.workspace import Workspace
from src.services.call_session import HANDLER_ID, STALE_THRESHOLD_SECONDS, CallSessionService
from src.services.campaign import CampaignService
from src.services.compliance import ActiveCallsPreventDeletion, lock_workspaces_for_deletion
from src.utils.time_utils import utcnow
from tests.conftest import active_session_for
from tests.handlers._factories import make_call_row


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
    assert session.handler_id is None


async def test_acquire_slot_is_idempotent_and_allows_the_owned_platform_caller_id(
    create_call,
    test_user,
    db_session,
):
    call = await create_call(phone_number_id=None)
    service = CallSessionService(db_session)

    first = await service.acquire_slot(call.id, None, test_user.workspace_id)
    second = await service.acquire_slot(call.id, None, test_user.workspace_id)

    assert second.id == first.id
    sessions = list(
        (
            await db_session.execute(
                select(CallSession).where(
                    CallSession.call_id == call.id,
                    CallSession.status.in_([CallSessionStatusEnum.CONNECTING, CallSessionStatusEnum.ACTIVE]),
                )
            )
        ).scalars()
    )
    assert sessions == [first]


async def test_activate_session_changes_status_to_active(create_call, create_phone_number, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

    await session_service.acquire_slot(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
    )

    session = await session_service.activate_session(call.id, call.assistant_config)

    assert session is not None
    assert session.status == CallSessionStatusEnum.ACTIVE
    assert session.handler_id is not None


async def test_activate_session_returns_none_if_no_connecting_session(db_session):
    session_service = CallSessionService(db_session)
    result = await session_service.activate_session(uuid4(), {})

    assert result is None


async def test_activate_session_has_one_owner(create_call, test_user, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    service = CallSessionService(db_session)
    await service.acquire_slot(call.id, None, test_user.workspace_id)

    first = await service.activate_session(call.id, call.assistant_config)
    second = await service.activate_session(call.id, {"system_prompt": "Не должно попасть в звонок"})

    assert first is not None
    assert first.handler_id == HANDLER_ID
    assert second is None
    await db_session.refresh(call)
    assert call.assistant_config.get("system_prompt") != "Не должно попасть в звонок"


async def test_runtime_configuration_is_persisted_only_by_the_independent_media_claimant(committed_billing_world):
    configs = ({"system_prompt": "Первый"}, {"system_prompt": "Второй"})
    for winner in (0, 1):
        async with async_session_maker() as db:
            call = make_call_row(
                workspace_id=committed_billing_world.workspace_id,
                assistant_id=None,
                status=CallStatusEnum.PROCESSING,
                assistant_config={"system_prompt": "Старый профиль"},
            )
            db.add(call)
            await db.commit()
            await CallSessionService(db).acquire_slot(call.id, None, call.workspace_id)
            call_id = call.id

        async with (
            async_session_maker() as first,
            async_session_maker() as second,
            async_session_maker() as observer,
        ):
            owner, contender = (first, second) if winner == 0 else (second, first)
            await owner.execute(select(Call).where(Call.id == call_id).with_for_update())
            owner_pid = await owner.scalar(select(func.pg_backend_pid()))
            contender_pid = await contender.scalar(select(func.pg_backend_pid()))
            assert owner_pid != contender_pid
            async with asyncio.TaskGroup() as tasks:
                losing_claim = tasks.create_task(
                    CallSessionService(contender).activate_session(call_id, configs[1 - winner])
                )
                async with asyncio.timeout(5):
                    while owner_pid not in await observer.scalar(select(func.pg_blocking_pids(contender_pid))):
                        await asyncio.sleep(0.01)
                winning_claim = await CallSessionService(owner).activate_session(call_id, configs[winner])
            assert winning_claim is not None
            assert losing_claim.result() is None
        async with async_session_maker() as db:
            persisted = await db.get_one(Call, call_id)
            sessions = list((await db.scalars(select(CallSession).where(CallSession.call_id == call_id))).all())
            assert persisted.assistant_config == configs[winner]
            assert len(sessions) == 1
            assert sessions[0].status is CallSessionStatusEnum.ACTIVE


async def test_terminal_media_admission_never_changes_the_profile(create_call, test_user, db_session):
    call = await create_call(status=CallStatusEnum.COMPLETED)
    original = dict(call.assistant_config)
    service = CallSessionService(db_session)
    await service.acquire_slot(call.id, None, test_user.workspace_id)

    assert await service.activate_session(call.id, {"system_prompt": "Новый профиль"}) is None

    await db_session.refresh(call)
    assert call.assistant_config == original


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
    await session_service.activate_session(call.id, call.assistant_config)

    result = await session_service.heartbeat(call.id)

    assert result is True

    updated_session = await active_session_for(db_session, call.id)
    assert updated_session is not None
    assert updated_session.last_heartbeat_at is not None


async def test_heartbeat_rejects_unowned_session(create_call, test_user, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    service = CallSessionService(db_session)
    session = await service.acquire_slot(call.id, None, test_user.workspace_id)

    assert await service.heartbeat(call.id) is False

    session.status = CallSessionStatusEnum.ACTIVE
    session.handler_id = "another-handler"
    await db_session.commit()
    assert await service.heartbeat(call.id) is False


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


async def test_end_session_does_not_close_another_handler_call(create_call, test_user, db_session):
    call = await create_call(status=CallStatusEnum.PROCESSING)
    session = CallSession(
        call_id=call.id,
        phone_number_id=None,
        workspace_id=test_user.workspace_id,
        status=CallSessionStatusEnum.ACTIVE,
        handler_id="another-handler",
    )
    db_session.add(session)
    await db_session.commit()

    ended = await CallSessionService(db_session).end_session(call.id, EndCallReasonEnum.ERROR, failed=True)

    assert ended is None
    await db_session.refresh(session)
    assert session.status == CallSessionStatusEnum.ACTIVE


async def test_cleanup_stale_sessions(create_call, create_phone_number, create_call_session, test_user, db_session):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await db_session.commit()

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

    session = await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow(),
    )
    await db_session.commit()
    session_id = session.id

    stale_count = await session_service.cleanup_stale_sessions()

    assert stale_count == 0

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


async def _stale_session(create_call_session, call, phone, test_user):
    return await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow() - timedelta(seconds=STALE_THRESHOLD_SECONDS + 10),
    )


async def test_cleanup_stale_sessions_errors_a_call_that_never_connected(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id, started_at=None)
    await db_session.commit()
    await _stale_session(create_call_session, call, phone, test_user)
    await db_session.commit()

    await session_service.cleanup_stale_sessions()

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.ERROR
    assert call.end_call_reason == EndCallReasonEnum.HEARTBEAT_TIMEOUT
    assert call.duration == 0
    assert call.ended_at is not None


async def test_cleanup_stale_sessions_completes_a_call_that_did_connect(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        started_at=utcnow() - timedelta(seconds=120),
    )
    await db_session.commit()
    await _stale_session(create_call_session, call, phone, test_user)
    await db_session.commit()

    await session_service.cleanup_stale_sessions()

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.end_call_reason == EndCallReasonEnum.HEARTBEAT_TIMEOUT
    assert 118 <= call.duration <= 125


async def test_cleanup_stale_sessions_leaves_an_already_terminal_call_intact(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(
        status=CallStatusEnum.COMPLETED,
        phone_number_id=phone.id,
        duration=42,
        end_call_reason=EndCallReasonEnum.USER_HANGUP,
    )
    await db_session.commit()
    await _stale_session(create_call_session, call, phone, test_user)
    await db_session.commit()

    await session_service.cleanup_stale_sessions()

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.COMPLETED
    assert call.duration == 42
    assert call.end_call_reason == EndCallReasonEnum.USER_HANGUP


async def test_cleanup_stale_sessions_leaves_a_live_call_processing(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id, started_at=utcnow())
    await db_session.commit()
    await create_call_session(
        call_id=call.id,
        phone_number_id=phone.id,
        workspace_id=test_user.workspace_id,
        last_heartbeat_at=utcnow(),
    )
    await db_session.commit()

    await session_service.cleanup_stale_sessions()

    await db_session.refresh(call)
    assert call.status == CallStatusEnum.PROCESSING


async def test_cleanup_stale_sessions_terminalizes_every_wedged_call(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    calls = []
    for _ in range(3):
        call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id, started_at=None)
        await db_session.commit()
        await _stale_session(create_call_session, call, phone, test_user)
        calls.append(call)
    await db_session.commit()

    stale_count = await session_service.cleanup_stale_sessions()

    assert stale_count == 3
    for call in calls:
        await db_session.refresh(call)
        assert call.status == CallStatusEnum.ERROR


async def test_cleanup_stale_sessions_unwedges_a_campaign_pinned_by_a_dead_call(
    create_call,
    create_phone_number,
    create_call_session,
    create_campaign,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    campaign = await create_campaign(status=CampaignStatusEnum.RUNNING)
    call = await create_call(
        status=CallStatusEnum.PROCESSING,
        phone_number_id=phone.id,
        started_at=None,
        campaign_id=campaign.id,
    )
    await db_session.commit()
    await _stale_session(create_call_session, call, phone, test_user)
    await db_session.commit()

    campaign_service = CampaignService(db_session)
    assert await campaign_service.check_and_complete_campaign(campaign.id) is False

    await session_service.cleanup_stale_sessions()

    assert await campaign_service.check_and_complete_campaign(campaign.id) is True
    await db_session.refresh(campaign)
    assert campaign.status == CampaignStatusEnum.COMPLETED


async def test_count_active_separates_the_platform_from_one_workspace(
    create_call,
    create_phone_number,
    create_call_session,
    test_user,
    db_session,
):
    session_service = CallSessionService(db_session)
    phone = await create_phone_number()
    other = Workspace(name="Neighbour", slug=f"neighbour-{uuid4().hex[:12]}")
    db_session.add(other)
    await db_session.flush()
    other_workspace = other.id

    for status in (CallSessionStatusEnum.ACTIVE, CallSessionStatusEnum.ACTIVE, CallSessionStatusEnum.CONNECTING):
        call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
        await create_call_session(
            call_id=call.id,
            phone_number_id=phone.id,
            workspace_id=test_user.workspace_id,
            status=status,
        )
    foreign_call = await create_call(status=CallStatusEnum.PROCESSING, phone_number_id=phone.id)
    await create_call_session(
        call_id=foreign_call.id,
        phone_number_id=phone.id,
        workspace_id=other_workspace,
        status=CallSessionStatusEnum.ACTIVE,
    )
    await db_session.commit()

    assert await session_service.count_active() == 3
    assert await session_service.count_active(test_user.workspace_id) == 2
    assert await session_service.count_active(other_workspace) == 1


async def test_first_dial_slot_waits_for_workspace_deletion_without_holding_the_call(
    committed_billing_world,
    monkeypatch,
):
    monkeypatch.setattr(CONFIG, "PLATFORM_CALLER_ID", "+70007654321")
    workspace_id = committed_billing_world.workspace_id
    async with async_session_maker() as db:
        call = make_call_row(workspace_id=workspace_id, assistant_id=None, status=CallStatusEnum.PROCESSING)
        db.add(call)
        await db.commit()

    async with async_session_maker() as eraser, async_session_maker() as dialer, async_session_maker() as observer:
        await eraser.execute(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
        eraser_pid = await eraser.scalar(select(func.pg_backend_pid()))
        dialer_pid = await dialer.scalar(select(func.pg_backend_pid()))
        async with asyncio.TaskGroup() as tasks:
            claim = tasks.create_task(
                CallSessionService(dialer).claim_outbound_dial(call.id, workspace_id, None, call.outgoing_number)
            )
            async with asyncio.timeout(5):
                while eraser_pid not in await observer.scalar(select(func.pg_blocking_pids(dialer_pid))):
                    await asyncio.sleep(0.01)
            try:
                with pytest.raises(ActiveCallsPreventDeletion):
                    await lock_workspaces_for_deletion(eraser, [workspace_id])
            finally:
                await eraser.rollback()
        assert claim.result()
        assert await observer.scalar(select(CallSession.id).where(CallSession.call_id == call.id))
        with pytest.raises(ActiveCallsPreventDeletion):
            await lock_workspaces_for_deletion(eraser, [workspace_id])
