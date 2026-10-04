from src.services.call import CallService


async def test_load_config_includes_teammates_minus_self(db_session, test_user, create_assistant, create_team):
    entry = await create_assistant(name="Reception")
    designer = await create_assistant(name="Designer")
    architect = await create_assistant(name="Architect")
    await create_team(name="Studio", member_ids=[entry.id, designer.id, architect.id])

    config = await CallService(db_session).load_assistant_config(entry.id, test_user.workspace_id)

    names = {t.name for t in config.teammates}
    assert names == {"Designer", "Architect"}
    assert config.assistant_id == entry.id
    assert "## Команда" not in config.system_prompt
    assert "Designer" not in config.system_prompt


async def test_reassigning_member_moves_team_and_clears_old_roster(
    db_session,
    test_user,
    create_assistant,
    create_team,
):
    a = await create_assistant(name="A")
    b = await create_assistant(name="B")
    shared = await create_assistant(name="Shared")
    await create_team(name="Team1", member_ids=[a.id, shared.id])
    await create_team(name="Team2", member_ids=[b.id, shared.id])

    cfg_a = await CallService(db_session).load_assistant_config(a.id, test_user.workspace_id)
    assert {t.name for t in cfg_a.teammates} == set()
    cfg_b = await CallService(db_session).load_assistant_config(b.id, test_user.workspace_id)
    assert {t.name for t in cfg_b.teammates} == {"Shared"}


async def test_load_config_captures_team_id(db_session, test_user, create_assistant, create_team):
    entry = await create_assistant(name="Reception")
    team = await create_team(name="Studio", member_ids=[entry.id])
    config = await CallService(db_session).load_assistant_config(entry.id, test_user.workspace_id)
    assert config.team_id == team.id


async def test_load_config_no_team_has_empty_roster(db_session, test_user, create_assistant):
    solo = await create_assistant(name="Solo")
    config = await CallService(db_session).load_assistant_config(solo.id, test_user.workspace_id)
    assert config.teammates == []
    assert config.team_id is None
    assert "## Команда" not in config.system_prompt


async def test_load_config_roster_is_workspace_scoped(
    db_session,
    test_user,
    create_test_user,
    create_assistant,
    create_team,
):
    other = await create_test_user()
    entry = await create_assistant(name="Mine")
    mate = await create_assistant(name="Mate")
    await create_team(name="MyTeam", member_ids=[entry.id, mate.id])
    foreign = await create_assistant(owner=other, name="Foreign")
    await create_team(owner=other, name="TheirTeam", member_ids=[foreign.id])

    config = await CallService(db_session).load_assistant_config(entry.id, test_user.workspace_id)
    assert {t.name for t in config.teammates} == {"Mate"}
