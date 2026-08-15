import pytest
from fastapi.routing import APIRoute

from src.enums.billing import SubscriptionStatusEnum
from src.main import app
from src.services.subscription_state import recovery_route_for

from ._spec import report, status_write_sites


def served_routes() -> set[tuple[str, str]]:

    found = set()
    stack = list(app.routes)
    while stack:
        route = stack.pop()
        contexts = getattr(route, "effective_route_contexts", None)
        if callable(contexts):
            for ctx in contexts():
                found.update((method, ctx.path) for method in ctx.methods if method != "HEAD")
        elif isinstance(route, APIRoute):
            found.update((method, route.path) for method in route.methods if method != "HEAD")
        stack.extend(getattr(route, "routes", []))
    return found


STATUS_CHOKEPOINT = "src/services/subscription_state.py"

ACTIVE = SubscriptionStatusEnum.ACTIVE
TRIALING = SubscriptionStatusEnum.TRIALING
PAST_DUE = SubscriptionStatusEnum.PAST_DUE
CANCELLED = SubscriptionStatusEnum.CANCELLED

ALLOWED_TRANSITIONS = {
    TRIALING: {ACTIVE, CANCELLED},
    ACTIVE: {PAST_DUE, CANCELLED},
    PAST_DUE: {ACTIVE, CANCELLED},
    CANCELLED: {ACTIVE},
}

SPEND_BLOCKING = {PAST_DUE, CANCELLED}


def test_the_machine_declares_every_status():
    assert set(ALLOWED_TRANSITIONS) == set(SubscriptionStatusEnum)


def test_no_status_is_a_trap():
    stuck = [s.value for s in SPEND_BLOCKING if ACTIVE not in ALLOWED_TRANSITIONS[s]]

    assert stuck == []


def test_only_the_chokepoint_changes_status():
    outside = [s for s in status_write_sites() if s.module != STATUS_CHOKEPOINT]

    assert report(outside) == ""


@pytest.mark.parametrize("blocking", sorted(SPEND_BLOCKING, key=lambda s: s.value))
def test_a_blocked_customer_can_always_reach_a_paid_state(blocking):

    route = recovery_route_for(blocking)

    assert route is not None
    assert route in served_routes()
