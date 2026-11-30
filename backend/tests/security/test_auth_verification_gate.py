import inspect
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute

from src.enums.common import WorkspaceRoleEnum
from src.main import app
from src.security.auth import (
    EMAIL_NOT_VERIFIED,
    require_verified_admin,
    require_verified_email,
    require_verified_jwt_member,
    require_verified_member,
    require_verified_owner,
    require_workspace_admin,
    require_workspace_member,
    require_workspace_owner,
)

VERIFIED_DEPENDENCIES = {
    require_verified_email,
    require_verified_member,
    require_verified_admin,
    require_verified_owner,
    require_verified_jwt_member,
}

GATED_ROUTES = [
    ("POST", "/api/knowledge"),
    ("POST", "/api/calls/dial"),
    ("POST", "/api/calls/test"),
    ("POST", "/api/phone-numbers/rental"),
    ("POST", "/api/phone-numbers/byoc/forwarding"),
    ("POST", "/api/phone-numbers/byoc/sip"),
    ("POST", "/api/billing/subscribe"),
    ("POST", "/api/billing/topup"),
    ("POST", "/api/billing/topup/invoice"),
    ("POST", "/api/billing/topup/sbp"),
    ("POST", "/api/campaigns/{campaign_id}/start"),
    ("POST", "/api/campaigns/{campaign_id}/rerun"),
    ("POST", "/api/campaigns/{campaign_id}/attest"),
    ("POST", "/api/workspace/request-invoice"),
    ("POST", "/api/workspace/request-sbp-payment"),
]

NEVER_GATED_ROUTES = [
    ("GET", "/api/calls"),
    ("POST", "/api/calls/{call_id}/hangup"),
    ("POST", "/api/calls/{call_id}/cancel"),
    ("POST", "/api/campaigns/{campaign_id}/pause"),
    ("POST", "/api/campaigns/{campaign_id}/stop"),
    ("POST", "/api/billing/cancel"),
    ("POST", "/api/billing/resume"),
    ("GET", "/api/billing/subscription"),
    ("GET", "/api/phone-numbers"),
]


def route_dependencies(route) -> set:
    seen = set()
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        if dependant is None:
            continue
        if dependant.call is not None:
            seen.add(dependant.call)
        stack.extend(dependant.dependencies)
    return seen


def api_routes() -> list:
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


def gated_paths() -> set[tuple[str, str]]:
    found = set()
    for route in api_routes():
        if route_dependencies(route) & VERIFIED_DEPENDENCIES:
            found.update((method, route.path) for method in route.methods if method != "HEAD")
    return found


def test_the_gate_covers_exactly_the_declared_routes():
    assert gated_paths() == set(GATED_ROUTES)


SPEND_CALLS = (
    "create_invoice_for_subscription",
    "apply_balance_delta",
    "settle_call_usage",
    "rent_number",
    "process_call_task",
    "start_campaign",
    "rerun_campaign",
    "initiate_topup",
    "create_rental",
    "create_sbp_payment_for_subscription",
)
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def spend_capable_paths() -> set[tuple[str, str]]:
    found = set()
    for route in api_routes():
        try:
            source = inspect.getsource(route.endpoint)
        except OSError, TypeError:
            continue
        if not any(f"{call}(" in source for call in SPEND_CALLS):
            continue
        found.update((method, route.path) for method in route.methods & WRITE_METHODS)
    return found


def test_no_route_that_spends_money_escapes_the_gate():
    ungated = sorted(spend_capable_paths() - gated_paths())

    assert ungated == []


def test_the_spend_scanner_still_sees_something():
    assert len(spend_capable_paths()) >= 3


@pytest.mark.parametrize(("method", "path"), NEVER_GATED_ROUTES)
def test_continuing_service_is_never_gated(method, path):
    assert (method, path) not in gated_paths()


def test_every_gated_route_still_carries_its_role_guard():
    role_guards = {require_workspace_member, require_workspace_admin, require_workspace_owner}
    for route in api_routes():
        deps = route_dependencies(route)
        if deps & VERIFIED_DEPENDENCIES:
            assert deps & role_guards


def test_the_gate_reads_the_flag_and_nothing_else():
    source = inspect.getsource(require_verified_email)
    assert "email_verified_at" in source


async def test_an_unverified_user_is_refused_with_a_machine_readable_reason(
    test_client,
    create_test_user,
    auth_headers_for,
):
    user = await create_test_user(email_verified=False)

    response = await test_client.post(
        "/calls/test",
        json={"phone_number": "+79001234567", "assistant_id": str(uuid4())},
        headers=auth_headers_for(user),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == EMAIL_NOT_VERIFIED


async def test_a_role_refusal_stays_distinguishable_from_a_verification_refusal(
    test_client,
    create_test_user,
    auth_headers_for,
):

    member = await create_test_user(workspace_role=WorkspaceRoleEnum.MEMBER)

    response = await test_client.post("/billing/topup", json={"amount_rub": 1000}, headers=auth_headers_for(member))

    assert response.status_code == 403
    assert response.json()["error"]["code"] != EMAIL_NOT_VERIFIED


ABSENT_ID = "00000000-0000-0000-0000-0000000000ff"
GATED_CALLS = [
    ("/calls/dial", {"phone_number": "+79001234567", "assistant_id": ABSENT_ID}),
    ("/calls/test", {"phone_number": "+79001234567", "assistant_id": ABSENT_ID}),
    ("/phone-numbers/rental", {"assistant_id": ABSENT_ID, "number_code": "test"}),
    ("/phone-numbers/byoc/forwarding", {"assistant_id": ABSENT_ID, "phone_number": "+79001234567"}),
    ("/billing/subscribe", {"plan_slug": "sprout"}),
    ("/billing/topup", {"amount_rub": 1000}),
    (f"/campaigns/{ABSENT_ID}/start", {}),
    (f"/campaigns/{ABSENT_ID}/rerun", {}),
    ("/workspace/request-invoice", {"plan_id": ABSENT_ID}),
]


@pytest.mark.parametrize(("path", "body"), GATED_CALLS, ids=[c[0] for c in GATED_CALLS])
async def test_every_gated_route_refuses_an_unverified_account(
    path,
    body,
    test_client,
    create_test_user,
    auth_headers_for,
):
    user = await create_test_user(email_verified=False)

    response = await test_client.post(path, json=body, headers=auth_headers_for(user))

    assert response.status_code == 403
    assert response.json()["error"]["code"] == EMAIL_NOT_VERIFIED


@pytest.mark.parametrize(("path", "body"), GATED_CALLS, ids=[c[0] for c in GATED_CALLS])
async def test_a_verified_account_is_never_refused_for_verification(path, body, test_client, test_user, auth_headers):
    response = await test_client.post(path, json=body, headers=auth_headers)

    if response.status_code == 403:
        assert response.json()["error"]["code"] != EMAIL_NOT_VERIFIED


async def test_an_unverified_user_still_reaches_everything_they_already_pay_for(
    test_client,
    create_test_user,
    auth_headers_for,
):
    user = await create_test_user(email_verified=False)
    headers = auth_headers_for(user)

    for path in ("/calls", "/phone-numbers", "/campaigns", "/assistants"):
        assert (await test_client.get(path, headers=headers)).status_code == 200


async def test_changing_the_address_drops_verification(test_client, test_user, auth_headers):
    response = await test_client.patch("/users/me", json={"email": "moved@example.com"}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["email_verified_at"] is None


async def test_a_swapped_address_is_refused_by_the_gate_again(test_client, test_user, auth_headers):
    await test_client.patch("/users/me", json={"email": "moved-again@example.com"}, headers=auth_headers)

    response = await test_client.post(
        "/calls/test",
        json={"phone_number": "+79001234567", "assistant_id": str(uuid4())},
        headers=auth_headers,
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == EMAIL_NOT_VERIFIED


async def test_a_profile_edit_cannot_launder_onto_a_disposable_domain(test_client, test_user, auth_headers):
    response = await test_client.patch("/users/me", json={"email": "abuse@mailinator.com"}, headers=auth_headers)

    assert response.status_code == 400


async def test_keeping_the_same_address_does_not_reset_verification(test_client, test_user, auth_headers):
    response = await test_client.patch(
        "/users/me",
        json={"email": test_user.user.email, "name": "Новое имя"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.json()["email_verified_at"] is not None


async def test_flipping_the_address_cannot_mail_bomb_a_stranger(test_client, test_user, auth_headers):
    with patch("src.api.users.send_verification_email_task.kiq", new_callable=AsyncMock) as kiq:
        for _ in range(6):
            await test_client.patch("/users/me", json={"email": "victim@example.com"}, headers=auth_headers)
            await test_client.patch("/users/me", json={"email": test_user.user.email}, headers=auth_headers)

    to_victim = [c for c in kiq.await_args_list if c.kwargs["to_email"] == "victim@example.com"]
    assert 1 <= len(to_victim) <= 3
