from unittest.mock import AsyncMock
from uuid import uuid4

from src.infrastructure.storage import recording_storage_key
from src.services.retention import RetentionService, legacy_recording_call_id


def test_only_root_level_call_recordings_count_as_legacy():
    call_id = uuid4()

    assert legacy_recording_call_id(f"{call_id}.mp3") == call_id
    assert legacy_recording_call_id(recording_storage_key(call_id)) is None
    assert legacy_recording_call_id("avatars/x/y.webp") is None
    assert legacy_recording_call_id("not-a-uuid.mp3") is None


async def test_the_plan_separates_owned_recordings_from_orphans(monkeypatch, db_session, create_call):
    call = await create_call()
    call.recording_key = f"{call.id}.mp3"
    await db_session.commit()
    orphan = f"{uuid4()}.mp3"
    monkeypatch.setattr(
        "src.services.retention.list_files",
        AsyncMock(return_value=[f"{call.id}.mp3", orphan, recording_storage_key(uuid4()), "avatars/a/b.webp"]),
    )

    plan = await RetentionService(db_session).plan_legacy_recording_moves()

    assert plan.owned == {call.id: f"{call.id}.mp3"}
    assert plan.orphans == [orphan]


async def test_moving_copies_owned_recordings_repoints_the_call_and_deletes_orphans(
    monkeypatch,
    db_session,
    create_call,
):
    call = await create_call()
    call.recording_key = f"{call.id}.mp3"
    await db_session.commit()
    orphan = f"{uuid4()}.mp3"
    monkeypatch.setattr("src.services.retention.list_files", AsyncMock(return_value=[f"{call.id}.mp3", orphan]))
    copy = AsyncMock()
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr("src.services.retention.copy_file", copy)
    monkeypatch.setattr("src.services.retention.delete_file", delete)
    service = RetentionService(db_session)

    moved, deleted = await service.move_legacy_recordings(await service.plan_legacy_recording_moves())

    assert (moved, deleted) == (1, 1)
    copy.assert_awaited_once_with(f"{call.id}.mp3", recording_storage_key(call.id))
    assert sorted(c.args[0] for c in delete.await_args_list) == sorted([f"{call.id}.mp3", orphan])
    await db_session.refresh(call)
    assert call.recording_key == recording_storage_key(call.id)
