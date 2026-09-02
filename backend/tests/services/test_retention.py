from datetime import timedelta
from unittest.mock import AsyncMock

from sqlalchemy import select, update

from src.models.call import Call
from src.models.workspace import Workspace
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.services.retention import RetentionService
from src.utils.time_utils import utcnow


async def _age_call(db_session, call_id, days):
    await db_session.execute(update(Call).where(Call.id == call_id).values(created_at=utcnow() - timedelta(days=days)))
    await db_session.commit()


async def _mark_demo_workspace(db_session, workspace_id):
    await db_session.execute(update(Workspace).where(Workspace.id == workspace_id).values(slug=DEMO_WORKSPACE_SLUG))
    await db_session.commit()


async def test_purge_expired_calls_deletes_old_keeps_recent(db_session, create_call, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    old = await create_call(with_recording=True)
    recent = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=400)

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 1
    mock_delete_file.assert_awaited_once_with(old.recording_key)
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Call).where(Call.id == recent.id))).scalar_one_or_none() is not None


async def test_purge_expired_calls_keeps_retry_handle_when_recording_delete_fails(
    db_session,
    create_call,
    monkeypatch,
):
    mock_delete_file = AsyncMock(side_effect=Exception("storage unavailable"))
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    old = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=400)

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 0
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is not None


async def test_purge_expired_calls_noop_when_none_expired(db_session, create_call, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    await create_call(with_recording=True)
    await db_session.commit()

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 0
    mock_delete_file.assert_not_awaited()


async def test_expired_demo_calls_are_destroyed_with_recordings(db_session, create_call, test_user, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    await _mark_demo_workspace(db_session, test_user.workspace_id)
    old = await create_call(with_recording=True)
    fresh = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=31)

    purged = await RetentionService(db_session).purge_demo_calls()

    assert purged == 1
    mock_delete_file.assert_awaited_once_with(old.recording_key)
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Call).where(Call.id == fresh.id))).scalar_one_or_none() is not None


async def test_demo_purge_never_touches_customer_workspaces(
    db_session,
    create_call,
    create_test_user,
    test_user,
    monkeypatch,
):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    await _mark_demo_workspace(db_session, test_user.workspace_id)
    customer = await create_test_user()
    old_customer_call = await create_call(owner=customer, with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old_customer_call.id, days=40)

    purged = await RetentionService(db_session).purge_demo_calls()

    assert purged == 0
    mock_delete_file.assert_not_awaited()
    call = (await db_session.execute(select(Call).where(Call.id == old_customer_call.id))).scalar_one_or_none()
    assert call is not None


async def test_demo_purge_is_a_noop_before_the_demo_workspace_exists(db_session, create_call, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    aged = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, aged.id, days=40)

    assert await RetentionService(db_session).purge_demo_calls() == 0
    mock_delete_file.assert_not_awaited()
