import re

import pytest
from fastapi.routing import APIRoute

from src.main import app
from src.security.auth import get_current_identity_user, get_current_jwt_user, get_current_user, reject_api_key

SERVICE_REACHABLE_IDENTITY_ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/api/workspace/invites"): "admin invites a colleague; the principal is recorded as the inviter",
    ("POST", "/api/campaigns"): "programmatic campaigns are what a key is for; the principal is created_by",
    ("POST", "/api/campaigns/{campaign_id}/clone"): "same as creating one; the principal is created_by",
}


def api_routes() -> list[APIRoute]:
    found = []
    stack = list(app.routes)
    while stack:
        route = stack.pop()
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts):
            found.extend(contexts())
        elif isinstance(route, APIRoute):
            found.append(route)
        stack.extend(getattr(route, "routes", []))
    return found


def route_dependencies(route: APIRoute) -> set:
    seen = set()
    stack = [getattr(route, "dependant", None)]
    while stack:
        dependant = stack.pop()
        if dependant is None:
            continue
        if dependant.call is not None:
            seen.add(dependant.call)
        stack.extend(dependant.dependencies)
    return seen


def person_scoped_routes() -> set[tuple[str, str]]:
    found = set()
    for route in api_routes():
        deps = route_dependencies(route)
        if get_current_user in deps or get_current_jwt_user in deps or get_current_identity_user in deps:
            found.update((method, route.path) for method in route.methods if method != "HEAD")
    return found


def human_only_routes() -> set[tuple[str, str]]:
    found = set()
    for route in api_routes():
        if reject_api_key in route_dependencies(route):
            found.update((method, route.path) for method in route.methods if method != "HEAD")
    return found


def test_every_person_scoped_route_refuses_a_service_credential():
    reachable_by_key = person_scoped_routes() - human_only_routes()

    assert reachable_by_key == set(SERVICE_REACHABLE_IDENTITY_ROUTES)


def test_no_api_key_can_manage_api_keys():
    managing = {
        (method, route.path)
        for route in api_routes()
        if route.path.startswith("/api/api-keys")
        for method in route.methods
        if method != "HEAD"
    }

    assert managing
    assert managing <= human_only_routes()


@pytest.mark.parametrize(
    ("method", "path"),
    sorted(person_scoped_routes() & human_only_routes()),
    ids=lambda v: str(v),
)
async def test_a_workspace_key_is_turned_away_from_the_person_behind_it(method, path, test_client, api_key_headers):
    response = await test_client.request(method, path.removeprefix("/api"), headers=api_key_headers, json={})

    assert response.status_code == 403


async def test_a_key_cannot_mint_another_key(test_client, api_key_headers):
    response = await test_client.post("/api-keys", headers=api_key_headers, json={"name": "second", "role": "admin"})

    assert response.status_code == 403


async def test_the_same_key_still_works_on_workspace_resources(test_client, api_key_headers):
    response = await test_client.get("/assistants", headers=api_key_headers)

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    sorted(SERVICE_REACHABLE_IDENTITY_ROUTES),
    ids=lambda v: str(v),
)
async def test_every_allowlisted_route_is_really_open_to_a_key(method, path, test_client, admin_api_key_headers):
    response = await test_client.request(method, path.removeprefix("/api"), headers=admin_api_key_headers, json={})

    assert response.status_code not in (401, 403)


SECRET_PARAM_RE = re.compile(r"(?:^|_)(token|secret|password|passwd|credential|api_key)s?(?:$|_)", re.IGNORECASE)


def test_the_secret_param_pattern_recognises_the_names_it_guards():
    for name in ("token", "verify_token", "reset_token", "secret", "api_key", "password"):
        assert SECRET_PARAM_RE.search(name)
    for name in ("key_id", "country_code", "campaign_id", "call_id"):
        assert not SECRET_PARAM_RE.search(name)


def test_no_route_carries_a_secret_in_its_url():
    offenders = []
    for route in api_routes():
        names = re.findall(r"\{(\w+)\}", route.path)
        names += [param.name for param in getattr(route.dependant, "query_params", [])]
        leaked = sorted({name for name in names if SECRET_PARAM_RE.search(name)})
        offenders += [f"{method} {route.path} carries {leaked}" for method in sorted(route.methods) if leaked]

    assert offenders == []
