from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from src.schemas.team_template import TEAM_TEMPLATES
from src.services.team import TeamService


async def test_create_team(test_client, auth_headers, create_assistant):
    a1 = await create_assistant(name="Reception")
    a2 = await create_assistant(name="Designer")

    resp = await test_client.post(
        "/teams",
        json={"name": "Studio", "description": "design agency", "member_ids": [str(a1.id), str(a2.id)]},
        headers=auth_headers,
    )

    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Studio"
    assert {m["id"] for m in body["members"]} == {str(a1.id), str(a2.id)}
    assert {m["name"] for m in body["members"]} == {"Reception", "Designer"}


async def test_create_team_duplicate_name_conflicts(test_client, auth_headers, create_team):
    await create_team(name="Dupe")
    resp = await test_client.post("/teams", json={"name": "Dupe"}, headers=auth_headers)
    assert resp.status_code == 409


async def test_create_team_blank_name_422(test_client, auth_headers):
    resp = await test_client.post("/teams", json={"name": ""}, headers=auth_headers)
    assert resp.status_code == 422


async def test_list_teams_paginated(test_client, auth_headers, create_team):
    await create_team(name="One")
    await create_team(name="Two")
    resp = await test_client.get("/teams", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 2
    assert {t["name"] for t in body["items"]} == {"One", "Two"}


async def test_get_team(test_client, auth_headers, create_team):
    team = await create_team(name="Fetch me")
    resp = await test_client.get(f"/teams/{team.id}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["name"] == "Fetch me"


async def test_get_team_not_found(test_client, auth_headers):
    resp = await test_client.get(f"/teams/{uuid4()}", headers=auth_headers)
    assert resp.status_code == 404


async def test_get_team_other_workspace_404(test_client, create_team, create_auth_headers):
    other_headers = await create_auth_headers()
    team = await create_team()  # owned by the default test_user workspace
    resp = await test_client.get(f"/teams/{team.id}", headers=other_headers)
    assert resp.status_code == 404


async def test_update_team_members(test_client, auth_headers, create_assistant, create_team):
    a1 = await create_assistant(name="A1")
    a2 = await create_assistant(name="A2")
    team = await create_team(member_ids=[a1.id])

    resp = await test_client.patch(
        f"/teams/{team.id}",
        json={"name": "Renamed", "member_ids": [str(a2.id)]},
        headers=auth_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Renamed"
    assert {m["id"] for m in body["members"]} == {str(a2.id)}


async def test_move_entry_directly_reports_both_valid_teams(test_client, auth_headers, create_assistant, create_team):
    moving = await create_assistant(name="Moving entry")
    remaining = await create_assistant(name="Remaining member")
    resident = await create_assistant(name="Destination entry")
    source = await create_team(member_ids=[moving.id, remaining.id], entry_assistant_id=moving.id)
    destination = await create_team(member_ids=[resident.id])

    response = await test_client.patch(
        f"/teams/{destination.id}",
        json={"member_ids": [str(resident.id), str(moving.id)]},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["entry_assistant_id"] == str(resident.id)
    for team_id, member_ids, entry_id in (
        (source.id, {str(remaining.id)}, str(remaining.id)),
        (destination.id, {str(moving.id), str(resident.id)}, str(resident.id)),
    ):
        fetched = await test_client.get(f"/teams/{team_id}", headers=auth_headers)
        assert fetched.status_code == 200
        assert {m["id"] for m in fetched.json()["members"]} == member_ids
        assert fetched.json()["entry_assistant_id"] == entry_id


async def test_update_team_duplicate_name_conflicts(test_client, auth_headers, create_team):
    await create_team(name="Taken")
    team = await create_team(name="Free")
    resp = await test_client.patch(f"/teams/{team.id}", json={"name": "Taken"}, headers=auth_headers)
    assert resp.status_code == 409


async def test_delete_team(test_client, auth_headers, create_team):
    team = await create_team()
    resp = await test_client.delete(f"/teams/{team.id}", headers=auth_headers)
    assert resp.status_code == 204
    assert (await test_client.get(f"/teams/{team.id}", headers=auth_headers)).status_code == 404


async def test_delete_team_not_found(test_client, auth_headers):
    resp = await test_client.delete(f"/teams/{uuid4()}", headers=auth_headers)
    assert resp.status_code == 404


async def test_clone_team(test_client, auth_headers, create_assistant, create_team):
    a1 = await create_assistant(name="Reception")
    team = await create_team(name="Studio", member_ids=[a1.id])

    resp = await test_client.post(f"/teams/{team.id}/clone", headers=auth_headers)

    assert resp.status_code == 201
    body = resp.json()
    assert body["id"] != str(team.id)
    assert body["name"] == "Studio (clone)"
    assert len(body["members"]) == 1
    assert body["members"][0]["id"] != str(a1.id)  # fresh copy, not the shared original
    assert body["entry_assistant_id"] == body["members"][0]["id"]


async def test_clone_team_not_found(test_client, auth_headers):
    resp = await test_client.post(f"/teams/{uuid4()}/clone", headers=auth_headers)
    assert resp.status_code == 404


async def test_team_endpoints_require_auth(test_client):
    assert (await test_client.get("/teams")).status_code == 401


async def test_list_team_templates(test_client, auth_headers):
    resp = await test_client.get("/teams/templates", headers=auth_headers)
    assert resp.status_code == 200
    templates = resp.json()["templates"]
    assert len(templates) in (6, 9)
    dental = next(t for t in templates if t["id"] == "dental_clinic")
    assert dental["icon"] and dental["name"]
    assert len(dental["members"]) >= 2
    assert all(m["name"] and m["role"] and m["voice"] for m in dental["members"])


async def test_apply_team_template_creates_team_and_members(test_client, auth_headers):
    resp = await test_client.post("/teams/templates/dental_clinic/apply", json={}, headers=auth_headers)
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "Стоматология / медцентр"
    assert len(body["members"]) == 3
    assert "Регистратор" in {m["name"] for m in body["members"]}

    # Members are real, listable assistants in the workspace.
    assistants = (await test_client.get("/assistants", headers=auth_headers)).json()
    names = {a["name"] for a in assistants["items"]}
    assert {"Регистратор", "Врач-консультант", "Менеджер по лечению"} <= names


async def test_apply_team_template_custom_name(test_client, auth_headers):
    resp = await test_client.post(
        "/teams/templates/auto_service/apply",
        json={"team_name": "Мой автосервис"},
        headers=auth_headers,
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "Мой автосервис"


async def test_apply_team_template_name_collision_suffixes(test_client, auth_headers):
    first = await test_client.post("/teams/templates/beauty_salon/apply", json={}, headers=auth_headers)
    second = await test_client.post("/teams/templates/beauty_salon/apply", json={}, headers=auth_headers)
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["name"] != second.json()["name"]
    assert second.json()["name"].endswith(" 2")


async def test_apply_unknown_template_404(test_client, auth_headers):
    resp = await test_client.post("/teams/templates/does_not_exist/apply", json={}, headers=auth_headers)
    assert resp.status_code == 404


async def test_team_templates_require_auth(test_client):
    assert (await test_client.get("/teams/templates")).status_code == 401


@pytest.mark.parametrize("template_id", list(TEAM_TEMPLATES))
async def test_apply_every_template_creates_full_team(test_client, auth_headers, template_id):
    template = TEAM_TEMPLATES[template_id]
    resp = await test_client.post(f"/teams/templates/{template_id}/apply", json={}, headers=auth_headers)
    assert resp.status_code == 201
    body = resp.json()
    assert len(body["members"]) == len(template.members)
    assert {m["name"] for m in body["members"]} == {tm.name for tm in template.members}


async def test_update_team_parallel_entry_conflict_returns_409(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr(
        TeamService, "update_team", AsyncMock(side_effect=IntegrityError("stmt", {}, Exception("duplicate")))
    )

    response = await test_client.patch(f"/teams/{uuid4()}", json={"member_ids": []}, headers=auth_headers)

    assert response.status_code == 409
    assert "параллельно" in response.json()["error"]["message"]
