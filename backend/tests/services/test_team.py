import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from src.infrastructure.db import db_context
from src.models.assistant import Assistant, assistant_knowledge_documents
from src.models.knowledge_document import KnowledgeDocument
from src.models.team import Team
from src.schemas.team import TeamCreate, TeamUpdate
from src.services import assistant as assistant_module
from src.services.assistant import AssistantService
from src.services.team import TeamService, current_entry_id


async def _is_entry(db_session, assistant_id) -> bool:
    result = await db_session.execute(select(Assistant.is_team_entry).where(Assistant.id == assistant_id))
    return result.scalar_one()


async def test_create_team_with_members(db_session, test_user, create_assistant):
    a1 = await create_assistant(name="Reception")
    a2 = await create_assistant(name="Designer")
    service = TeamService(db_session)

    team = await service.create_team(
        TeamCreate(name="Studio", description="design agency", member_ids=[a1.id, a2.id]),
        test_user.workspace_id,
    )

    assert team.name == "Studio"
    assert {m.id for m in team.members} == {a1.id, a2.id}


async def test_member_belongs_to_a_single_team(db_session, test_user, create_assistant):
    shared = await create_assistant(name="Shared")
    service = TeamService(db_session)
    t1 = await service.create_team(TeamCreate(name="T1", member_ids=[shared.id]), test_user.workspace_id)
    t2 = await service.create_team(TeamCreate(name="T2", member_ids=[shared.id]), test_user.workspace_id)

    # 1:N: adding `shared` to T2 moves it out of T1.
    t1_reloaded = await service.get_team_by_id(t1.id, test_user.workspace_id)
    assert t1_reloaded.members == []
    assert {m.id for m in t2.members} == {shared.id}


async def test_create_team_empty_is_allowed(db_session, test_user):
    team = await TeamService(db_session).create_team(TeamCreate(name="Empty"), test_user.workspace_id)
    assert team.members == []


async def test_create_team_silently_drops_foreign_workspace_members(
    db_session,
    test_user,
    create_test_user,
    create_assistant,
):
    other = await create_test_user()
    mine = await create_assistant(name="Mine")
    theirs = await create_assistant(owner=other, name="Theirs")

    team = await TeamService(db_session).create_team(
        TeamCreate(name="Mixed", member_ids=[mine.id, theirs.id]),
        test_user.workspace_id,
    )
    # Only the same-workspace assistant is linked; the foreign one is dropped.
    assert {m.id for m in team.members} == {mine.id}


async def test_get_team_by_id_workspace_scoped(db_session, test_user, create_test_user, create_team):
    other = await create_test_user()
    team = await create_team()
    service = TeamService(db_session)

    assert await service.get_team_by_id(team.id, test_user.workspace_id) is not None
    assert await service.get_team_by_id(team.id, other.workspace_id) is None


async def test_update_team_replaces_members(db_session, test_user, create_assistant, create_team):
    a1 = await create_assistant(name="A1")
    a2 = await create_assistant(name="A2")
    a3 = await create_assistant(name="A3")
    team = await create_team(member_ids=[a1.id, a2.id])
    service = TeamService(db_session)

    updated = await service.update_team(team.id, TeamUpdate(member_ids=[a2.id, a3.id]), test_user.workspace_id)
    assert {m.id for m in updated.members} == {a2.id, a3.id}


async def test_update_team_omitted_members_left_untouched(db_session, test_user, create_assistant, create_team):
    a1 = await create_assistant(name="Keep")
    team = await create_team(member_ids=[a1.id])
    service = TeamService(db_session)

    updated = await service.update_team(team.id, TeamUpdate(name="Renamed"), test_user.workspace_id)
    assert updated.name == "Renamed"
    assert {m.id for m in updated.members} == {a1.id}  # membership unchanged when member_ids omitted


async def test_update_team_empty_member_ids_clears(db_session, test_user, create_assistant, create_team):
    a1 = await create_assistant(name="Solo")
    team = await create_team(member_ids=[a1.id])
    service = TeamService(db_session)

    updated = await service.update_team(team.id, TeamUpdate(member_ids=[]), test_user.workspace_id)
    assert updated.members == []


async def test_update_team_not_found_returns_none(db_session, test_user):
    result = await TeamService(db_session).update_team(uuid4(), TeamUpdate(name="x"), test_user.workspace_id)
    assert result is None


async def test_create_team_defaults_entry_to_a_member(db_session, test_user, create_assistant):
    a1 = await create_assistant(name="Reception")
    a2 = await create_assistant(name="Designer")
    team = await TeamService(db_session).create_team(
        TeamCreate(name="Studio", member_ids=[a1.id, a2.id]), test_user.workspace_id
    )
    assert current_entry_id(team.members) in {a1.id, a2.id}


async def test_create_team_honors_explicit_entry(db_session, test_user, create_assistant):
    a1 = await create_assistant(name="Reception")
    a2 = await create_assistant(name="Designer")
    team = await TeamService(db_session).create_team(
        TeamCreate(name="Studio", member_ids=[a1.id, a2.id], entry_assistant_id=a2.id), test_user.workspace_id
    )
    assert current_entry_id(team.members) == a2.id


async def test_create_team_rejects_entry_outside_roster(db_session, test_user, create_assistant):
    member = await create_assistant(name="Member")
    outsider = await create_assistant(name="Outsider")
    with pytest.raises(HTTPException) as exc:
        await TeamService(db_session).create_team(
            TeamCreate(name="Studio", member_ids=[member.id], entry_assistant_id=outsider.id),
            test_user.workspace_id,
        )
    assert exc.value.status_code == 422


async def test_update_team_reassigns_entry_when_removed(db_session, test_user, create_assistant, create_team):
    a1 = await create_assistant(name="A1")
    a2 = await create_assistant(name="A2")
    team = await create_team(member_ids=[a1.id, a2.id])
    service = TeamService(db_session)
    await service.update_team(team.id, TeamUpdate(entry_assistant_id=a1.id), test_user.workspace_id)
    # Drop the pinned entry from the roster → entry must move to the remaining member.
    updated = await service.update_team(team.id, TeamUpdate(member_ids=[a2.id]), test_user.workspace_id)
    assert current_entry_id(updated.members) == a2.id


async def test_update_team_clears_flag_on_dropped_entry(db_session, test_user, create_assistant, create_team):
    a1 = await create_assistant(name="A1")
    a2 = await create_assistant(name="A2")
    team = await create_team(member_ids=[a1.id, a2.id])
    service = TeamService(db_session)
    await service.update_team(team.id, TeamUpdate(entry_assistant_id=a1.id), test_user.workspace_id)

    await service.update_team(team.id, TeamUpdate(member_ids=[a2.id]), test_user.workspace_id)
    # The dropped entry is now teamless — its flag must be cleared, not left dangling.
    assert await _is_entry(db_session, a1.id) is False
    assert await _is_entry(db_session, a2.id) is True


async def test_dropped_entry_can_join_team_with_existing_entry(db_session, test_user, create_assistant, create_team):
    a1 = await create_assistant(name="A1")
    b1 = await create_assistant(name="B1")
    service = TeamService(db_session)
    team_a = await create_team(member_ids=[a1.id])
    team_b = await create_team(member_ids=[b1.id])
    await service.update_team(team_a.id, TeamUpdate(entry_assistant_id=a1.id), test_user.workspace_id)
    await service.update_team(team_b.id, TeamUpdate(entry_assistant_id=b1.id), test_user.workspace_id)

    await service.update_team(team_a.id, TeamUpdate(member_ids=[]), test_user.workspace_id)
    updated_b = await service.update_team(team_b.id, TeamUpdate(member_ids=[b1.id, a1.id]), test_user.workspace_id)

    assert {m.id for m in updated_b.members} == {a1.id, b1.id}
    assert current_entry_id(updated_b.members) == b1.id  # exactly one entry, unchanged
    assert await _is_entry(db_session, a1.id) is False


@pytest.mark.parametrize("populated_destination", [False, True], ids=["empty", "populated"])
@pytest.mark.parametrize("select_moved_entry", [False, True], ids=["default-entry", "explicit-entry"])
async def test_move_entry_directly_repairs_both_teams(
    db_session,
    test_user,
    create_assistant,
    create_team,
    populated_destination,
    select_moved_entry,
):
    moving = await create_assistant(name="Moving entry")
    remaining = await create_assistant(name="Remaining member")
    resident = await create_assistant(name="Destination entry")
    source = await create_team(member_ids=[moving.id, remaining.id], entry_assistant_id=moving.id)
    destination = await create_team(member_ids=[resident.id] if populated_destination else [])
    member_ids = [moving.id, resident.id] if populated_destination else [moving.id]
    update_data = {"member_ids": member_ids}
    if select_moved_entry:
        update_data["entry_assistant_id"] = moving.id

    updated = await TeamService(db_session).update_team(
        destination.id,
        TeamUpdate(**update_data),
        test_user.workspace_id,
    )

    expected_entry = resident.id if populated_destination and not select_moved_entry else moving.id
    assert {m.id for m in updated.members} == set(member_ids)
    assert current_entry_id(updated.members) == expected_entry
    rows = (
        await db_session.execute(
            select(Assistant.id, Assistant.team_id, Assistant.is_team_entry).where(
                Assistant.id.in_([moving.id, remaining.id, resident.id])
            )
        )
    ).all()
    assert {assistant_id: (team_id, entry) for assistant_id, team_id, entry in rows} == {
        moving.id: (destination.id, expected_entry == moving.id),
        remaining.id: (source.id, True),
        resident.id: (destination.id, expected_entry == resident.id) if populated_destination else (None, False),
    }


async def test_create_team_from_entries_repairs_source_teams(db_session, test_user, create_assistant, create_team):
    a_entry = await create_assistant(name="A entry")
    a_remaining = await create_assistant(name="A remaining")
    b_entry = await create_assistant(name="B entry")
    b_remaining = await create_assistant(name="B remaining")
    team_a = await create_team(member_ids=[a_entry.id, a_remaining.id], entry_assistant_id=a_entry.id)
    team_b = await create_team(member_ids=[b_entry.id, b_remaining.id], entry_assistant_id=b_entry.id)

    created = await TeamService(db_session).create_team(
        TeamCreate(name="Combined", member_ids=[a_entry.id, b_entry.id], entry_assistant_id=b_entry.id),
        test_user.workspace_id,
    )

    assert {m.id for m in created.members} == {a_entry.id, b_entry.id}
    assert current_entry_id(created.members) == b_entry.id
    rows = (
        await db_session.execute(
            select(Assistant.id, Assistant.team_id, Assistant.is_team_entry).where(
                Assistant.id.in_([a_entry.id, a_remaining.id, b_entry.id, b_remaining.id])
            )
        )
    ).all()
    assert {assistant_id: (team_id, entry) for assistant_id, team_id, entry in rows} == {
        a_entry.id: (created.id, False),
        a_remaining.id: (team_a.id, True),
        b_entry.id: (created.id, True),
        b_remaining.id: (team_b.id, True),
    }


@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("initially_assigned", [False, True], ids=["unassigned", "assigned"])
async def test_membership_move_rejects_an_owner_changed_before_team_locks(
    committed_billing_world,
    assistant_create_factory,
    monkeypatch,
    operation,
    initially_assigned,
):
    workspace_id = committed_billing_world.workspace_id
    async with db_context() as setup:
        members = [
            Assistant(
                workspace_id=workspace_id,
                **assistant_create_factory(name=name).model_dump(exclude={"knowledge_document_ids"}),
            )
            for name in ("Moving", "A remaining", "B resident", "C resident")
        ]
        setup.add_all(members)
        await setup.commit()
        moving, a_remaining, b_resident, c_resident = members
        service = TeamService(setup)
        team_a = await service.create_team(
            TeamCreate(
                name="A",
                member_ids=[moving.id, a_remaining.id] if initially_assigned else [a_remaining.id],
                entry_assistant_id=moving.id if initially_assigned else a_remaining.id,
            ),
            workspace_id,
        )
        team_b = await service.create_team(TeamCreate(name="B", member_ids=[b_resident.id]), workspace_id)
        team_c = await service.create_team(TeamCreate(name="C", member_ids=[c_resident.id]), workspace_id)

    async with db_context() as first:
        service = TeamService(first)
        resolve_members = service._resolve_members

        async def move_after_snapshot(member_ids, workspace_id):
            resolved = await resolve_members(member_ids, workspace_id)
            async with db_context() as second:
                await TeamService(second).update_team(
                    team_b.id,
                    TeamUpdate(member_ids=[moving.id, b_resident.id], entry_assistant_id=moving.id),
                    workspace_id,
                )
            return resolved

        monkeypatch.setattr(service, "_resolve_members", move_after_snapshot)
        with pytest.raises(HTTPException) as conflict:
            if operation == "create":
                await service.create_team(TeamCreate(name="D", member_ids=[moving.id]), workspace_id)
            else:
                await service.update_team(team_c.id, TeamUpdate(member_ids=[moving.id, c_resident.id]), workspace_id)
        assert conflict.value.status_code == 409
        await first.rollback()

    async with db_context() as verification:
        rows = (
            await verification.execute(
                select(Assistant.id, Assistant.team_id, Assistant.is_team_entry).where(
                    Assistant.workspace_id == workspace_id
                )
            )
        ).all()
        assert {assistant_id: (team_id, entry) for assistant_id, team_id, entry in rows} == {
            moving.id: (team_b.id, True),
            a_remaining.id: (team_a.id, True),
            b_resident.id: (team_b.id, False),
            c_resident.id: (team_c.id, True),
        }
        assert set(await verification.scalars(select(Team.id).where(Team.workspace_id == workspace_id))) == {
            team_a.id,
            team_b.id,
            team_c.id,
        }


@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("delete_first", [False, True], ids=["move-first", "delete-first"])
async def test_delete_source_team_and_move_member_do_not_deadlock(
    committed_billing_assistant,
    assistant_create_factory,
    monkeypatch,
    operation,
    delete_first,
):
    moving = committed_billing_assistant
    workspace_id = moving.workspace_id
    async with db_context() as setup:
        remaining = await AssistantService(setup).stage_assistant(
            assistant_create_factory(name="Remaining member"),
            workspace_id,
        )
        resident = await AssistantService(setup).stage_assistant(
            assistant_create_factory(name="Destination entry"),
            workspace_id,
        )
        source = await TeamService(setup).create_team(
            TeamCreate(
                name="Source",
                member_ids=[moving.id, remaining.id],
                entry_assistant_id=moving.id,
            ),
            workspace_id,
        )
        destination = (
            await TeamService(setup).create_team(TeamCreate(name="Destination", member_ids=[resident.id]), workspace_id)
            if operation == "update"
            else None
        )

    paused = asyncio.Event()
    resume = asyncio.Event()
    async with db_context() as movement, db_context() as deletion, db_context() as observer:
        movement_pid = await movement.scalar(select(func.pg_backend_pid()))
        deletion_pid = await deletion.scalar(select(func.pg_backend_pid()))
        observer_pid = await observer.scalar(select(func.pg_backend_pid()))
        assert len({movement_pid, deletion_pid, observer_pid}) == 3
        move_service = TeamService(movement)
        delete_service = TeamService(deletion)
        loaded_source = await delete_service.get_team_by_id(source.id, workspace_id)
        assert {member.id for member in loaded_source.members} == {moving.id, remaining.id}
        assert current_entry_id(loaded_source.members) == moving.id

        if delete_first:
            execute = deletion.execute

            async def clear_entries_then_pause(statement, *args, **kwargs):
                result = await execute(statement, *args, **kwargs)
                if statement.is_update and statement.table.name == Assistant.__tablename__:
                    assert result.rowcount == 2
                    paused.set()
                    await resume.wait()
                return result

            monkeypatch.setattr(deletion, "execute", clear_entries_then_pause)
        else:
            lock_members = move_service._lock_members_for_move

            async def pause_before_member_locks(members, team_ids):
                assert source.id in team_ids
                paused.set()
                await resume.wait()
                return await lock_members(members, team_ids)

            monkeypatch.setattr(move_service, "_lock_members_for_move", pause_before_member_locks)

        async def move_member():
            if operation == "create":
                result = await move_service.create_team(
                    TeamCreate(name="Destination", member_ids=[moving.id], entry_assistant_id=moving.id),
                    workspace_id,
                )
            else:
                result = await move_service.update_team(
                    destination.id,
                    TeamUpdate(member_ids=[moving.id, resident.id], entry_assistant_id=moving.id),
                    workspace_id,
                )
            assert result is not None
            return result.id

        async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
            if delete_first:
                deleting = requests.create_task(delete_service.delete_team(source.id, workspace_id))
                await paused.wait()
                moving_member = requests.create_task(move_member())
            else:
                moving_member = requests.create_task(move_member())
                await paused.wait()
                deleting = requests.create_task(delete_service.delete_team(source.id, workspace_id))

            blocked_pid, holder_pid = (movement_pid, deletion_pid) if delete_first else (deletion_pid, movement_pid)
            while holder_pid not in await observer.scalar(select(func.pg_blocking_pids(blocked_pid))):
                await asyncio.sleep(0.01)
            assert not deleting.done()
            assert not moving_member.done()
            assert await observer.scalar(select(Assistant.team_id).where(Assistant.id == moving.id)) == source.id
            resume.set()

        assert deleting.result() is True
        destination_id = moving_member.result()

    async with db_context() as verification:
        rows = (
            await verification.execute(
                select(Assistant.id, Assistant.team_id, Assistant.is_team_entry).where(
                    Assistant.workspace_id == workspace_id
                )
            )
        ).all()
        assert {assistant_id: (team_id, entry) for assistant_id, team_id, entry in rows} == {
            moving.id: (destination_id, True),
            remaining.id: (None, False),
            resident.id: (destination_id, False) if operation == "update" else (None, False),
        }
        assert set(await verification.scalars(select(Team.id).where(Team.workspace_id == workspace_id))) == {
            destination_id
        }


async def test_delete_team_keeps_member_assistants(db_session, test_user, create_assistant, create_team):
    member = await create_assistant(name="Survivor")
    team = await create_team(member_ids=[member.id])
    service = TeamService(db_session)

    assert await service.delete_team(team.id, test_user.workspace_id) is True
    assert await service.get_team_by_id(team.id, test_user.workspace_id) is None
    # Member assistant is untouched by team deletion.
    assert await AssistantService(db_session).get_assistant_by_id(member.id, test_user.workspace_id) is not None


async def test_delete_team_not_found(db_session, test_user):
    assert await TeamService(db_session).delete_team(uuid4(), test_user.workspace_id) is False


async def test_delete_team_wrong_workspace_keeps_members(
    db_session,
    test_user,
    create_test_user,
    create_assistant,
    create_team,
):
    other = await create_test_user()
    member = await create_assistant(name="Survivor")
    team = await create_team(member_ids=[member.id], entry_assistant_id=member.id)

    assert await TeamService(db_session).delete_team(team.id, other.workspace_id) is False

    assert await db_session.scalar(select(Team.workspace_id).where(Team.id == team.id)) == test_user.workspace_id
    assert (
        await db_session.execute(select(Assistant.team_id, Assistant.is_team_entry).where(Assistant.id == member.id))
    ).one() == (team.id, True)


async def test_delete_team_clears_entry_flag(db_session, test_user, create_assistant, create_team):
    member = await create_assistant(name="Survivor")
    team = await create_team(member_ids=[member.id])
    service = TeamService(db_session)
    await service.update_team(team.id, TeamUpdate(entry_assistant_id=member.id), test_user.workspace_id)

    await service.delete_team(team.id, test_user.workspace_id)
    # The surviving assistant is now teamless and must not retain the entry flag.
    assert await _is_entry(db_session, member.id) is False


async def test_clone_team_deep_clones_members_and_remaps_entry(db_session, test_user, create_assistant):
    a1 = await create_assistant(name="Reception")
    a2 = await create_assistant(name="Designer")
    service = TeamService(db_session)
    source = await service.create_team(
        TeamCreate(
            name="Studio",
            description="design agency",
            member_ids=[a1.id, a2.id],
            entry_assistant_id=a2.id,
        ),
        test_user.workspace_id,
    )

    clone = await service.clone_team(source.id, test_user.workspace_id)

    assert clone.id != source.id
    assert clone.name == "Studio (clone)"
    assert clone.description == "design agency"
    # 1:N forbids sharing members, so the clone gets its own fresh copies.
    clone_member_ids = {m.id for m in clone.members}
    assert len(clone_member_ids) == 2
    assert clone_member_ids.isdisjoint({a1.id, a2.id})
    # Entry maps to the *cloned* counterpart of the source entry, not the original.
    clone_entry_id = current_entry_id(clone.members)
    assert clone_entry_id in clone_member_ids
    entry_clone = next(m for m in clone.members if m.id == clone_entry_id)
    assert entry_clone.name.startswith("Designer")

    # Source team and its members are untouched.
    source_reloaded = await service.get_team_by_id(source.id, test_user.workspace_id)
    assert {m.id for m in source_reloaded.members} == {a1.id, a2.id}
    assert current_entry_id(source_reloaded.members) == a2.id


async def test_clone_team_preserves_each_members_connection_allowlists(
    db_session,
    test_user,
    create_assistant,
    create_team,
):
    integration_id, mcp_id = uuid4(), uuid4()
    policies = {
        "Disabled": ([], []),
        "Selected": ([str(integration_id)], [str(mcp_id)]),
        "Unrestricted": (None, None),
    }
    members = [
        await create_assistant(
            name=name,
            enabled_integration_connection_ids=integration_ids,
            enabled_mcp_connection_ids=mcp_ids,
        )
        for name, (integration_ids, mcp_ids) in policies.items()
    ]
    source = await create_team(member_ids=[m.id for m in members], entry_assistant_id=members[0].id)

    clone = await TeamService(db_session).clone_team(source.id, test_user.workspace_id)

    assert len(clone.members) == len(policies)
    for member in clone.members:
        await db_session.refresh(member)
        assert (member.enabled_integration_connection_ids, member.enabled_mcp_connection_ids) == policies[
            member.name.removesuffix(" (clone)")
        ]
    assert next(m for m in clone.members if m.is_team_entry).name == "Disabled (clone)"


@pytest.mark.parametrize("fail_second_member", [False, True], ids=["commit", "rollback"])
async def test_team_clone_knowledge_jobs_follow_whole_team_commit(
    committed_billing_assistant,
    committed_assistant_documents,
    assistant_create_factory,
    monkeypatch,
    fail_second_member,
):
    source = committed_billing_assistant
    document = committed_assistant_documents[0]
    async with db_context() as setup:
        member = await AssistantService(setup).get_assistant_by_id(source.id, source.workspace_id)
        loaded_doc = await setup.get(KnowledgeDocument, document.id)
        member.knowledge_documents = [loaded_doc]
        second_member = Assistant(
            workspace_id=source.workspace_id,
            knowledge_documents=[loaded_doc],
            **assistant_create_factory(name="Second").model_dump(exclude={"knowledge_document_ids"}),
        )
        setup.add(second_member)
        await setup.commit()
        team = await TeamService(setup).create_team(
            TeamCreate(name="Knowledge team", member_ids=[member.id, second_member.id], entry_assistant_id=member.id),
            source.workspace_id,
        )

    observed = []

    async def consume_enqueue(assistant_id, document_ids):
        async with db_context() as worker:
            assistant = await worker.get(Assistant, UUID(assistant_id))
            roster = (
                set(await worker.scalars(select(Assistant.id).where(Assistant.team_id == assistant.team_id)))
                if assistant is not None
                else set()
            )
            linked = set(
                await worker.scalars(
                    select(assistant_knowledge_documents.c.assistant_id).where(
                        assistant_knowledge_documents.c.assistant_id.in_(roster),
                        assistant_knowledge_documents.c.knowledge_document_id == document.id,
                    )
                )
            )
            observed.append((roster, linked, document_ids))

    monkeypatch.setattr("src.services.assistant.attach_documents_to_assistant_task.kiq", consume_enqueue)
    if fail_second_member:
        real_clone_name = assistant_module.generate_clone_name
        calls = 0

        async def fail_second_name(base_name, check_exists, max_length):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("injected clone failure")
            return await real_clone_name(base_name, check_exists, max_length)

        monkeypatch.setattr(assistant_module, "generate_clone_name", fail_second_name)
    async with db_context() as db:
        if fail_second_member:
            with pytest.raises(RuntimeError, match="injected clone failure"):
                await TeamService(db).clone_team(team.id, source.workspace_id)
            await db.rollback()
        else:
            clone = await TeamService(db).clone_team(team.id, source.workspace_id)
            clone_ids = {m.id for m in clone.members}

    if fail_second_member:
        assert observed == []
        async with db_context() as verification:
            assert set(
                await verification.scalars(select(Assistant.id).where(Assistant.workspace_id == source.workspace_id))
            ) == {source.id, second_member.id}
    else:
        assert len(clone_ids) == 2
        assert observed == [(clone_ids, clone_ids, [str(document.id)])] * 2


@pytest.mark.parametrize("failure_at", ["second_member", "team_entry"])
async def test_clone_team_rolls_back_all_copies_on_failure(
    db_session,
    test_user,
    create_assistant,
    create_team,
    monkeypatch,
    failure_at,
):
    members = [await create_assistant(name=name) for name in ("Reception", "Designer")]
    source = await create_team(name="Studio", member_ids=[m.id for m in members], entry_assistant_id=members[1].id)
    workspace_id, source_id = test_user.workspace_id, source.id
    original_ids = {m.id for m in members}
    original_entry_id = members[1].id
    real_clone_name = assistant_module.generate_clone_name
    calls = 0

    async def fail_second_name(base_name, check_exists, max_length):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected clone failure")
        return await real_clone_name(base_name, check_exists, max_length)

    async def fail_entry(self, team_id, entry_id):
        raise RuntimeError("injected clone failure")

    with monkeypatch.context() as fault:
        if failure_at == "second_member":
            fault.setattr(assistant_module, "generate_clone_name", fail_second_name)
        else:
            fault.setattr(TeamService, "_flag_entry", fail_entry)
        with pytest.raises(RuntimeError, match="injected clone failure"):
            await TeamService(db_session).clone_team(source_id, workspace_id)
        await db_session.rollback()

    assistant_rows = (
        await db_session.execute(
            select(Assistant.id, Assistant.team_id, Assistant.is_team_entry).where(
                Assistant.workspace_id == workspace_id
            )
        )
    ).all()
    assert {assistant_id for assistant_id, _, _ in assistant_rows} == original_ids
    assert {team_id for _, team_id, _ in assistant_rows} == {source_id}
    assert {assistant_id for assistant_id, _, entry in assistant_rows if entry} == {original_entry_id}
    assert set(await db_session.scalars(select(Team.id).where(Team.workspace_id == workspace_id))) == {source_id}

    clone = await TeamService(db_session).clone_team(source_id, workspace_id)
    assert clone.name == "Studio (clone)"
    assert {m.name for m in clone.members} == {"Reception (clone)", "Designer (clone)"}
    assert next(m for m in clone.members if m.is_team_entry).name == "Designer (clone)"
    assert len(set(await db_session.scalars(select(Assistant.id).where(Assistant.workspace_id == workspace_id)))) == 4


async def test_clone_team_not_found_returns_none(db_session, test_user):
    assert await TeamService(db_session).clone_team(uuid4(), test_user.workspace_id) is None


async def test_clone_empty_team(db_session, test_user, create_team):
    source = await create_team(name="Empty")
    clone = await TeamService(db_session).clone_team(source.id, test_user.workspace_id)
    assert clone.members == []
    assert current_entry_id(clone.members) is None


async def test_check_name_exists(db_session, test_user, create_team):
    team = await create_team(name="Unique")
    service = TeamService(db_session)

    assert await service.check_name_exists("Unique", test_user.workspace_id, exclude_team_id=None) is True
    assert await service.check_name_exists("Unique", test_user.workspace_id, exclude_team_id=team.id) is False
    assert await service.check_name_exists("Other", test_user.workspace_id, exclude_team_id=None) is False


async def test_list_teams_search_and_scope(db_session, test_user, create_test_user, create_team):
    other = await create_test_user()
    await create_team(name="Alpha team")
    await create_team(name="Beta team")
    await create_team(owner=other, name="Foreign team")
    service = TeamService(db_session)

    teams, total = await service.list_teams(test_user.workspace_id)
    assert total == 2  # foreign workspace excluded

    teams, total = await service.list_teams(test_user.workspace_id, search="Alpha")
    assert total == 1
    assert teams[0].name == "Alpha team"


async def test_apply_unknown_template_returns_none(db_session, test_user):
    assert await TeamService(db_session).apply_template("does_not_exist", test_user.workspace_id) is None


async def test_apply_template_is_atomic_on_member_failure(db_session, test_user, monkeypatch):
    real_stage = AssistantService.stage_assistant
    calls = {"n": 0}

    async def flaky_stage(self, data, workspace_id):
        calls["n"] += 1
        if calls["n"] == 3:  # dental_clinic has 3 members — fail on the last
            raise RuntimeError("boom")
        return await real_stage(self, data, workspace_id)

    monkeypatch.setattr(AssistantService, "stage_assistant", flaky_stage)

    with pytest.raises(RuntimeError):
        await TeamService(db_session).apply_template("dental_clinic", test_user.workspace_id)

    await db_session.rollback()  # mirror the request boundary discarding the failed transaction

    ws = test_user.workspace_id
    assistants = (await db_session.execute(select(Assistant).where(Assistant.workspace_id == ws))).scalars().all()
    teams = (await db_session.execute(select(Team).where(Team.workspace_id == ws))).scalars().all()
    assert assistants == []  # the two already-staged members were rolled back
    assert teams == []
