import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import CallSessionStatusEnum, CallStatusEnum
from src.handlers.call_helpers.persistence import persist_recording
from src.infrastructure.db import db_context
from src.infrastructure.storage import delete_file, get_file, recording_storage_key, save_file
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.workspace import Workspace
from src.services import compliance as compliance_module
from src.services.call_session import HANDLER_ID, CallSessionService
from src.services.compliance import (
    ActiveCallsPreventDeletion,
    ComplianceService,
    defer_external_deletion,
    retry_pending_external_deletions,
)
from src.utils.time_utils import utcnow


async def _queue_recording(call, key):
    async with db_context() as db:
        await defer_external_deletion(
            db,
            ExternalObjectKindEnum.STORAGE_OBJECT,
            key,
            call.workspace_id,
            RuntimeError("uncertain adoption"),
        )
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        pending.next_attempt_at = utcnow() - timedelta(seconds=1)
        await db.commit()


async def _open_recording_session(call):
    async with db_context() as db:
        db.add(
            CallSession(
                call_id=call.id,
                workspace_id=call.workspace_id,
                status=CallSessionStatusEnum.ACTIVE,
                handler_id=HANDLER_ID,
            )
        )
        await db.commit()


@pytest.mark.parametrize("adoption_first", [True, False])
async def test_deferred_cleanup_and_adoption_preserve_the_recording_in_both_orders(
    committed_handler,
    monkeypatch,
    adoption_first,
):
    call = committed_handler.call
    await _open_recording_session(call)
    key = recording_storage_key(call.id)
    audio = b"retained recording"
    await save_file(key, audio, "audio/mpeg")
    await _queue_recording(call, key)
    reached, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        async with db_context() as db:
            execute = db.execute
            selected = False

            async def held_selection(statement, *args, **kwargs):
                nonlocal selected
                result = await execute(statement, *args, **kwargs)
                if not selected:
                    selected = True
                    reached.set()
                    await release.wait()
                return result

            monkeypatch.setattr(db, "execute", held_selection)
            return await retry_pending_external_deletions(db)

    task = asyncio.create_task(cleanup())
    try:
        await asyncio.wait_for(reached.wait(), timeout=5)
        if adoption_first:
            assert await persist_recording(call, key, [0.5], 1.0)
        release.set()
        result = await asyncio.wait_for(task, timeout=5)
        assert result == {"due": 1, "finished": 0, "failed": 0, "alerted": 0}
        if not adoption_first:
            assert await persist_recording(call, key, [0.5], 1.0)
    finally:
        release.set()
        await task
    assert await get_file(key) == audio
    async with db_context() as db:
        assert (await db.execute(select(Call.recording_key).where(Call.id == call.id))).scalar_one() == key
        assert (await db.execute(select(PendingExternalDeletion.id))).scalars().all() == []


@pytest.mark.parametrize("ownership", ["uncertain", "adopted", "legacy"])
async def test_deferred_cleanup_respects_session_closure_and_adopted_ownership(committed_handler, ownership):
    call = committed_handler.call
    await _open_recording_session(call)
    call.status = CallStatusEnum.COMPLETED
    await committed_handler._persist_call_safe()
    key = f"{call.id}.mp3" if ownership == "legacy" else recording_storage_key(call.id)
    audio = b"live owned recording"
    await save_file(key, audio, "audio/mpeg")
    if ownership != "uncertain":
        assert await persist_recording(call, key, [0.5], 1.0)
    await _queue_recording(call, key)

    async with db_context() as db:
        assert (await retry_pending_external_deletions(db))["finished"] == 0
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        assert pending.attempts == 1
    assert await get_file(key) == audio

    async with db_context() as db:
        assert await CallSessionService(db).end_session(call.id, failed=True)
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        pending.next_attempt_at = utcnow() - timedelta(seconds=1)
        await db.commit()
        assert (await retry_pending_external_deletions(db))["finished"] == (1 if ownership == "uncertain" else 0)
        assert (await db.execute(select(Call.id).where(Call.id == call.id))).scalar_one() == call.id
    if ownership == "uncertain":
        assert await get_file(key) is None
        assert not await persist_recording(call, key, [0.5], 1.0)
        return
    assert await get_file(key) == audio

    async with db_context() as db:
        erased = await ComplianceService(db).erase_by_phone(call.called_number, call.workspace_id)
        assert erased.calls_deleted == 1
        assert (erased.recordings_deleted, erased.recordings_deferred) == (1, 0)
    async with db_context() as db:
        assert (await db.execute(select(PendingExternalDeletion.id))).scalars().all() == []
    assert await get_file(key) is None


@pytest.mark.parametrize("storage_fails", [False, True])
async def test_phone_erasure_commits_its_rows_and_releases_the_workspace_before_storage(
    committed_handler,
    monkeypatch,
    storage_fails,
):
    call = committed_handler.call
    await _open_recording_session(call)
    call.status = CallStatusEnum.COMPLETED
    await committed_handler._persist_call_safe()
    key = recording_storage_key(call.id)
    audio = b"phone erasure recording"
    await save_file(key, audio, "audio/mpeg")
    assert await persist_recording(call, key, [0.5], 1.0)
    async with db_context() as db:
        with pytest.raises(ActiveCallsPreventDeletion):
            await ComplianceService(db).erase_by_phone(call.called_number, call.workspace_id)
        assert (await db.execute(select(Call.recording_key).where(Call.id == call.id))).scalar_one() == key
        assert (
            await db.execute(select(CallSession.status).where(CallSession.call_id == call.id))
        ).scalar_one() is CallSessionStatusEnum.ACTIVE
        ended = await CallSessionService(db).end_session(call.id)
        assert ended.status is CallSessionStatusEnum.ENDED
    reached, release = asyncio.Event(), asyncio.Event()

    async def held_delete(reference):
        assert reference == key
        reached.set()
        await release.wait()
        if storage_fails:
            raise RuntimeError("storage unavailable")
        return await delete_file(reference)

    async def erase():
        async with db_context() as db:
            return await ComplianceService(db).erase_by_phone(call.called_number, call.workspace_id)

    monkeypatch.setattr(compliance_module, "delete_file", held_delete)
    task = asyncio.create_task(erase())
    try:
        await asyncio.wait_for(reached.wait(), timeout=5)
        async with db_context() as db:
            assert (
                await db.execute(
                    select(Workspace.id).where(Workspace.id == call.workspace_id).with_for_update(nowait=True)
                )
            ).scalar_one() == call.workspace_id
            assert (await db.execute(select(Call.id).where(Call.id == call.id))).scalar_one_or_none() is None
            pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
            assert pending.reference == key
            assert pending.workspace_id == call.workspace_id
            await db.commit()
        assert await get_file(key) == audio
    finally:
        release.set()
        result = await asyncio.wait_for(task, timeout=5)
    assert result.calls_deleted == 1
    assert (result.recordings_deleted, result.recordings_deferred) == ((0, 1) if storage_fails else (1, 0))
    async with db_context() as db:
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one_or_none()
        if storage_fails:
            assert pending.last_error == "storage unavailable"
            pending.next_attempt_at = utcnow() - timedelta(seconds=1)
            await db.commit()
            monkeypatch.setattr(compliance_module, "delete_file", delete_file)
            assert (await retry_pending_external_deletions(db))["finished"] == 1
        else:
            assert pending is None
    assert await get_file(key) is None


@pytest.mark.parametrize(
    "status", [CallSessionStatusEnum.ENDED, CallSessionStatusEnum.FAILED, CallSessionStatusEnum.STALE]
)
async def test_a_terminal_session_without_an_end_timestamp_cannot_block_cleanup(committed_handler, status):
    call = committed_handler.call
    await _open_recording_session(call)
    key = recording_storage_key(call.id)
    await save_file(key, b"abandoned recording", "audio/mpeg")
    await _queue_recording(call, key)
    async with db_context() as db:
        await db.execute(update(CallSession).where(CallSession.call_id == call.id).values(status=status))
        await db.commit()
        assert (
            await db.execute(select(CallSession.ended_at).where(CallSession.call_id == call.id))
        ).scalar_one() is None
        assert not await persist_recording(call, key, [0.5], 1.0)
        assert (await retry_pending_external_deletions(db))["finished"] == 1
        assert (await db.execute(select(Call.recording_key).where(Call.id == call.id))).scalar_one() is None
    assert await get_file(key) is None
