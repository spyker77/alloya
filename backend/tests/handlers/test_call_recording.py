import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from src.enums.common import WorkspaceRoleEnum
from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import AudioSourceEnum, CallSessionStatusEnum, CallStatusEnum
from src.handlers import call as call_module
from src.handlers.call_helpers.audio import CallRecorder, CallRecording
from src.handlers.call_helpers.constants import AUDIO
from src.infrastructure.db import db_context
from src.infrastructure.storage import get_file, recording_storage_key, save_file
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.user import User
from src.models.workspace_membership import WorkspaceMembership
from src.services.call_session import HANDLER_ID, CallSessionService
from src.services.compliance import ActiveCallsPreventDeletion, ComplianceService, retry_pending_external_deletions
from src.services.user import UserService
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow
from tests.handlers._factories import make_call_handler
from tests.handlers.call_helpers._recording_audio import CALLER_HZ, OURS_HZ, decode_channels, sine, tone_level


async def _finished_recording(handler):
    async with db_context() as db:
        db.add(
            CallSession(
                call_id=handler.call.id,
                workspace_id=handler.call.workspace_id,
                status=CallSessionStatusEnum.ACTIVE,
                handler_id=HANDLER_ID,
            )
        )
        await db.commit()
    handler.recorder = Mock(spec=CallRecorder)
    recording = CallRecording(b"synthetic recording", [0.5], 1.0)
    handler.recorder.stop.return_value = recording
    return recording


async def _erase_recording_owner(handler, entrypoint, user_id):
    call_id, workspace_id, phone = handler.call.id, handler.call.workspace_id, handler.call.called_number
    async with db_context() as db:
        recording_key = (await db.execute(select(Call.recording_key).where(Call.id == call_id))).scalar_one()
        pending_before = (
            await db.execute(
                select(PendingExternalDeletion.id, PendingExternalDeletion.reference).where(
                    PendingExternalDeletion.workspace_id == workspace_id
                )
            )
        ).all()
        assert (
            await db.execute(select(CallSession.status).where(CallSession.call_id == call_id))
        ).scalar_one() is CallSessionStatusEnum.ACTIVE
        with pytest.raises(ActiveCallsPreventDeletion):
            if entrypoint == "phone":
                await ComplianceService(db).erase_by_phone(phone, workspace_id)
            elif entrypoint == "workspace":
                await WorkspaceService(db).delete_workspace(workspace_id)
            else:
                await UserService(db).delete_user(user_id)
        assert (await db.execute(select(Call.recording_key).where(Call.id == call_id))).scalar_one() == recording_key
        assert (
            await db.execute(select(CallSession.status).where(CallSession.call_id == call_id))
        ).scalar_one() is CallSessionStatusEnum.ACTIVE
        pending_after = (
            await db.execute(
                select(PendingExternalDeletion.id, PendingExternalDeletion.reference).where(
                    PendingExternalDeletion.workspace_id == workspace_id
                )
            )
        ).all()
        assert set(pending_after) == set(pending_before)
        ended = await CallSessionService(db).end_session(call_id)
        assert ended is not None and ended.status is CallSessionStatusEnum.ENDED
    async with db_context() as db:
        if entrypoint == "phone":
            erased = await ComplianceService(db).erase_by_phone(phone, workspace_id)
            assert erased.calls_deleted == 1
            return erased
        elif entrypoint == "workspace":
            assert await WorkspaceService(db).delete_workspace(workspace_id)
        else:
            assert (await UserService(db).delete_user(user_id)).workspace_deleted


async def test_a_finished_call_keeps_a_stereo_recording_and_its_waveform(db_session, create_call):
    call = await create_call()
    handler = make_call_handler(call_id=str(call.id), call=call)
    handler.recorder = CallRecorder()
    handler.recorder.start()
    handler.recorder.enqueue(AudioSourceEnum.CALLER, sine(0.6, CALLER_HZ, 12000))
    handler.recorder.enqueue(AudioSourceEnum.ASSISTANT, sine(0.6, OURS_HZ, 12000))
    await asyncio.sleep(0.7)
    db_session.add(CallSession(call_id=call.id, workspace_id=call.workspace_id, status=CallSessionStatusEnum.ACTIVE))
    await db_session.commit()

    await handler._save_recording()

    saved = (
        await db_session.execute(select(Call).where(Call.id == call.id).execution_options(populate_existing=True))
    ).scalar_one()
    left, right = decode_channels(await get_file(saved.recording_key))
    assert saved.recording_key == f"recordings/{call.id}.mp3"
    assert len(saved.recording_peaks) == AUDIO.WAVEFORM_PEAKS
    assert saved.recording_duration >= 0.6
    assert tone_level(left, CALLER_HZ) > 30 * tone_level(left, OURS_HZ)
    assert tone_level(right, OURS_HZ) > 30 * tone_level(right, CALLER_HZ)


@pytest.mark.parametrize("entrypoint", ["phone", "workspace", "account"])
@pytest.mark.parametrize("erasure_first", [True, False])
async def test_erasure_during_upload_cannot_leave_an_orphan_recording(
    committed_handler,
    monkeypatch,
    entrypoint,
    erasure_first,
):
    handler = committed_handler
    handler.call.status = CallStatusEnum.COMPLETED
    await handler._persist_call_safe()
    recording = await _finished_recording(handler)
    user_id = None
    if entrypoint == "account":
        async with db_context() as db:
            user = User(email=f"recording-{handler.call.id}@example.com", password_hash="unused")
            db.add(user)
            await db.flush()
            db.add(
                WorkspaceMembership(
                    user_id=user.id,
                    workspace_id=handler.call.workspace_id,
                    role=WorkspaceRoleEnum.OWNER,
                    joined_at=utcnow(),
                )
            )
            await db.commit()
            user_id = user.id
    uploaded, release = asyncio.Event(), asyncio.Event()
    keys = []

    async def held_upload(key, data, content_type):
        await save_file(key, data, content_type)
        keys.append(key)
        uploaded.set()
        await release.wait()
        return key

    monkeypatch.setattr(call_module, "save_file", held_upload)
    saving = asyncio.create_task(handler._save_recording())
    try:
        await asyncio.wait_for(uploaded.wait(), timeout=5)
        if not erasure_first:
            release.set()
            await asyncio.wait_for(saving, timeout=5)
            assert await get_file(keys[0]) == recording.mp3
        await _erase_recording_owner(handler, entrypoint, user_id)
    finally:
        release.set()
        await saving
    assert await get_file(keys[0]) is None
    assert (handler.call.recording_key is None) == erasure_first
    async with db_context() as db:
        assert (await db.execute(select(Call.id).where(Call.id == handler.call.id))).scalar_one_or_none() is None
        assert (await db.execute(select(PendingExternalDeletion.id))).scalars().all() == []


async def test_an_upload_with_a_lost_acknowledgment_adopts_the_stored_bytes(committed_handler, monkeypatch):
    handler = committed_handler
    recording = await _finished_recording(handler)

    async def lost_ack(key, data, content_type):
        await save_file(key, data, content_type)
        raise RuntimeError("PUT acknowledgment lost")

    upload = AsyncMock(side_effect=lost_ack)
    monkeypatch.setattr(call_module, "save_file", upload)
    await handler._save_recording()

    key = recording_storage_key(handler.call.id)
    async with db_context() as db:
        stored = (
            await db.execute(
                select(Call.recording_key, Call.recording_peaks, Call.recording_duration).where(
                    Call.id == handler.call.id
                )
            )
        ).one()
        assert (await db.execute(select(PendingExternalDeletion.id))).scalars().all() == []
    assert stored == (key, recording.peaks, recording.duration)
    assert await get_file(key) == recording.mp3
    assert upload.await_count == 1


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("persistent_failure", [False, True])
async def test_adoption_failure_recovers_once_or_keeps_its_durable_owner(
    committed_handler,
    monkeypatch,
    committed,
    persistent_failure,
):
    handler = committed_handler
    recording = await _finished_recording(handler)
    persist = call_module.persist_recording
    attempts = 0

    async def uncertain_adoption(call, key, peaks, duration):
        nonlocal attempts
        attempts += 1
        if attempts == 1 or persistent_failure:
            if committed:
                assert await persist(call, key, peaks, duration)
            raise RuntimeError("adoption acknowledgment lost" if committed else "adoption transaction failed")
        return await persist(call, key, peaks, duration)

    monkeypatch.setattr(call_module, "persist_recording", uncertain_adoption)
    await handler._save_recording()

    key = recording_storage_key(handler.call.id)
    adopted = committed or not persistent_failure
    assert attempts == 2
    async with db_context() as db:
        stored = (
            await db.execute(
                select(
                    Call.recording_key,
                    Call.recording_peaks,
                    Call.recording_duration,
                ).where(Call.id == handler.call.id)
            )
        ).one()
        pending = (await db.execute(select(PendingExternalDeletion))).scalars().all()
        assert len(pending) == (0 if adopted else 1)
        if pending:
            assert pending[0].reference == key
            assert pending[0].kind is ExternalObjectKindEnum.STORAGE_OBJECT
            pending[0].next_attempt_at = utcnow() - timedelta(seconds=1)
            await db.commit()
            result = await retry_pending_external_deletions(db)
            assert result["finished"] == 0
            assert await get_file(key) == recording.mp3
            assert await CallSessionService(db).end_session(handler.call.id, failed=True)
            pending[0].next_attempt_at = utcnow() - timedelta(seconds=1)
            await db.commit()
            assert (await retry_pending_external_deletions(db))["finished"] == 1
    assert stored == ((key, recording.peaks, recording.duration) if adopted else (None, None, None))
    assert await get_file(key) == (recording.mp3 if adopted else None)


async def test_cleanup_reservation_failure_prevents_upload(committed_handler, monkeypatch):
    handler = committed_handler
    await _finished_recording(handler)
    upload = AsyncMock()
    monkeypatch.setattr(call_module, "save_file", upload)
    monkeypatch.setattr(
        call_module,
        "defer_external_deletion",
        AsyncMock(side_effect=RuntimeError("database unavailable")),
    )

    await handler._save_recording()

    upload.assert_not_awaited()
    assert await get_file(recording_storage_key(handler.call.id)) is None


async def test_an_unreadable_upload_outcome_keeps_cleanup_until_erasure(committed_handler, monkeypatch):
    handler = committed_handler
    handler.call.status = CallStatusEnum.COMPLETED
    await handler._persist_call_safe()
    recording = await _finished_recording(handler)

    async def lost_ack(key, data, content_type):
        await save_file(key, data, content_type)
        raise RuntimeError("PUT acknowledgment lost")

    monkeypatch.setattr(call_module, "save_file", lost_ack)
    monkeypatch.setattr(call_module, "get_file", AsyncMock(side_effect=RuntimeError("read unavailable")))
    await handler._save_recording()

    key = recording_storage_key(handler.call.id)
    assert await get_file(key) == recording.mp3
    async with db_context() as db:
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        assert pending.reference == key
        assert (await db.execute(select(Call.recording_key).where(Call.id == handler.call.id))).scalar_one() is None
    await _erase_recording_owner(handler, "phone", None)
    async with db_context() as db:
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        pending.next_attempt_at = utcnow() - timedelta(seconds=1)
        await db.commit()
        assert (await retry_pending_external_deletions(db))["finished"] == 1
    assert await get_file(key) is None


async def test_a_failed_upload_is_disposed_after_its_media_session_ends(committed_handler, monkeypatch):
    handler = committed_handler
    recording = await _finished_recording(handler)

    async def unacknowledged_upload(key, data, content_type):
        await save_file(key, data, content_type)
        raise RuntimeError("PUT acknowledgment lost")

    monkeypatch.setattr(call_module, "save_file", unacknowledged_upload)
    monkeypatch.setattr(call_module, "get_file", AsyncMock(return_value=None))
    await handler._save_recording()

    key = recording_storage_key(handler.call.id)
    assert await get_file(key) == recording.mp3
    async with db_context() as db:
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        assert await CallSessionService(db).end_session(handler.call.id, failed=True)
        pending.next_attempt_at = utcnow() - timedelta(seconds=1)
        await db.commit()
        assert (await retry_pending_external_deletions(db))["finished"] == 1
        assert (await db.execute(select(Call.recording_key).where(Call.id == handler.call.id))).scalar_one() is None
        assert (await db.execute(select(PendingExternalDeletion.id))).scalars().all() == []
    assert await get_file(key) is None
    assert not await call_module.persist_recording(handler.call, key, recording.peaks, recording.duration)


async def test_rejected_upload_retains_cleanup_when_immediate_deletion_fails(committed_handler, monkeypatch):
    handler = committed_handler
    handler.call.status = CallStatusEnum.COMPLETED
    await handler._persist_call_safe()
    recording = await _finished_recording(handler)

    async def erase_after_upload(key, data, content_type):
        await save_file(key, data, content_type)
        await _erase_recording_owner(handler, "phone", None)
        return key

    monkeypatch.setattr(call_module, "save_file", erase_after_upload)
    monkeypatch.setattr(call_module, "delete_file", AsyncMock(side_effect=RuntimeError("storage unavailable")))
    await handler._save_recording()

    key = recording_storage_key(handler.call.id)
    assert await get_file(key) == recording.mp3
    async with db_context() as db:
        pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
        assert pending.reference == key
        pending.next_attempt_at = utcnow() - timedelta(seconds=1)
        await db.commit()
        assert (await retry_pending_external_deletions(db))["finished"] == 1
    assert await get_file(key) is None


async def test_a_put_finishing_after_phone_erasure_keeps_then_settles_its_cleanup_handle(
    committed_handler,
    monkeypatch,
):
    handler = committed_handler
    handler.call.status = CallStatusEnum.COMPLETED
    await handler._persist_call_safe()
    recording = await _finished_recording(handler)
    key = recording_storage_key(handler.call.id)
    reached, release = asyncio.Event(), asyncio.Event()

    async def held_put(reference, data, content_type):
        assert reference == key
        assert data == recording.mp3
        reached.set()
        await release.wait()
        return await save_file(reference, data, content_type)

    monkeypatch.setattr(call_module, "save_file", held_put)
    task = asyncio.create_task(handler._save_recording())
    try:
        await asyncio.wait_for(reached.wait(), timeout=5)
        assert await get_file(key) is None
        erased = await _erase_recording_owner(handler, "phone", None)
        assert (erased.recordings_deleted, erased.recordings_deferred) == (0, 0)
        async with db_context() as db:
            pending = (await db.execute(select(PendingExternalDeletion))).scalar_one()
            assert pending.reference == key
            assert pending.workspace_id == handler.call.workspace_id
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=5)
    assert await get_file(key) is None
    assert handler.call.recording_key is None
    async with db_context() as db:
        assert (await db.execute(select(PendingExternalDeletion.id))).scalars().all() == []
