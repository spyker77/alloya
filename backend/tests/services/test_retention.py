from datetime import timedelta
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, update

from src.models.call import Call
from src.services.retention import RetentionService
from src.utils.time_utils import utcnow


async def _age_call(db_session, call_id, days):
    await db_session.execute(update(Call).where(Call.id == call_id).values(created_at=utcnow() - timedelta(days=days)))
    await db_session.commit()


@patch("src.services.retention.delete_file", new_callable=AsyncMock)
async def test_purge_expired_calls_deletes_old_keeps_recent(mock_delete_file, db_session, create_call):
    old = await create_call(with_recording=True)
    recent = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=400)

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 1
    mock_delete_file.assert_awaited_once_with(old.recording_key)
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Call).where(Call.id == recent.id))).scalar_one_or_none() is not None


@patch("src.services.retention.delete_file", new_callable=AsyncMock)
async def test_purge_expired_calls_recording_failure_is_best_effort(mock_delete_file, db_session, create_call):
    mock_delete_file.side_effect = Exception("storage unavailable")
    old = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=400)

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 1
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is None


@patch("src.services.retention.delete_file", new_callable=AsyncMock)
async def test_purge_expired_calls_noop_when_none_expired(mock_delete_file, db_session, create_call):
    await create_call(with_recording=True)
    await db_session.commit()

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 0
    mock_delete_file.assert_not_awaited()
