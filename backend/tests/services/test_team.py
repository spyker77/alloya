from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from src.models.assistant import Assistant
from src.models.team import Team
from src.schemas.team import TeamCreate, TeamUpdate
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
