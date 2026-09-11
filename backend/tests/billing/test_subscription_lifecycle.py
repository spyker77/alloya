import pytest
from fastapi.routing import APIRoute

from src.enums.billing import SubscriptionStatusEnum
from src.main import app
from src.services.subscription_state import ALLOWED_TRANSITIONS, recovery_route_for

from ._spec import (
    INTEGRATION_STATUS_CHOKEPOINT,
    INTEGRATION_STATUS_CREATION_SITES,
    PHONE_STATUS_CHOKEPOINT,
    conflict_status_update_sites,
    discarded_cancellation_release_sites,
    dunning_anchor_write_sites,
    dunning_progress_mutation_sites,
    integration_status_mutation_sites,
    live_plan_write_sites,
    pending_change_write_sites,
    period_write_sites,
    phone_status_mutation_sites,
    plan_row_write_sites,
    rental_anchor_write_sites,
    rental_clock_write_sites,
    report,
    status_write_sites,
    unsettled_live_plan_writes,
)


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
PERIOD_CHOKEPOINT = "src/services/subscription_period.py"
RENTAL_CLOCK_CHOKEPOINT = "src/services/rental_period.py"
PENDING_CHANGE_CHOKEPOINT = "src/services/subscription_schedule.py"
DUNNING_CHOKEPOINT = "src/services/subscription_state.py"
PLAN_CATALOG_CHOKEPOINT = "src/services/plan_catalog.py"
LIVE_PLAN_SETTLEMENTS = {
    "src/services/payment_plan_change.py": "an upgrade the customer paid for now",
    "src/services/payment_settlement.py": "a plan purchase that settled",
    "src/services/renewal_settlement.py": "a renewal that settled, scheduled change included",
}

ACTIVE = SubscriptionStatusEnum.ACTIVE
TRIALING = SubscriptionStatusEnum.TRIALING
PAST_DUE = SubscriptionStatusEnum.PAST_DUE
CANCELLED = SubscriptionStatusEnum.CANCELLED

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


def test_only_the_chokepoint_moves_a_billing_period():
    outside = [site for site in period_write_sites() if site.module != PERIOD_CHOKEPOINT]

    assert report(outside) == ""


def test_only_the_chokepoint_schedules_a_plan_change():
    outside = [site for site in pending_change_write_sites() if site.module != PENDING_CHANGE_CHOKEPOINT]

    assert report(outside) == ""


def test_the_live_plan_only_ever_moves_where_a_period_is_settled():
    outside = [site for site in live_plan_write_sites() if site.module not in LIVE_PLAN_SETTLEMENTS]

    assert report(outside) == ""


def test_every_live_plan_write_decides_the_prepaid_blend():
    assert report(unsettled_live_plan_writes()) == ""


def test_only_the_chokepoint_moves_the_rental_clock():
    outside = [site for site in rental_clock_write_sites() if site.module != RENTAL_CLOCK_CHOKEPOINT]

    assert report(outside) == ""


def test_only_the_chokepoint_anchors_the_rental_month():
    outside = [site for site in rental_anchor_write_sites() if site.module != RENTAL_CLOCK_CHOKEPOINT]

    assert report(outside) == ""


def test_only_the_chokepoint_stamps_the_dunning_anchor():
    outside = [site for site in dunning_anchor_write_sites() if site.module != DUNNING_CHOKEPOINT]

    assert report(outside) == ""


def test_no_caller_drops_the_phones_a_cancellation_released():
    assert report(discarded_cancellation_release_sites()) == ""


def test_only_the_catalog_writes_plan_rows():
    outside = [site for site in plan_row_write_sites() if site.module != PLAN_CATALOG_CHOKEPOINT]

    assert report(outside) == ""


def test_only_the_dunning_chokepoints_advance_the_unpaid_ladder():
    outside = [s for s in dunning_progress_mutation_sites() if s.module != "src/services/subscription_state.py"]

    assert report(outside) == ""


def test_only_the_phone_chokepoint_moves_a_number_between_states():
    outside = [s for s in phone_status_mutation_sites() if s.module != PHONE_STATUS_CHOKEPOINT]

    assert report(outside) == ""


def test_only_the_integration_chokepoint_moves_a_connection_between_states():
    outside = [
        s
        for s in integration_status_mutation_sites()
        if s.module != INTEGRATION_STATUS_CHOKEPOINT
        and f"{s.module}::{s.func}" not in INTEGRATION_STATUS_CREATION_SITES
    ]

    assert report(outside) == ""


def test_no_upsert_anywhere_flips_a_status_behind_its_chokepoint():
    assert report(conflict_status_update_sites()) == ""


def test_the_chokepoint_guards_can_see_the_writes_they_police():
    assert [s.module for s in phone_status_mutation_sites()] == [PHONE_STATUS_CHOKEPOINT]
    assert INTEGRATION_STATUS_CHOKEPOINT in [s.module for s in integration_status_mutation_sites()]
    assert all(
        f"{s.module}::{s.func}" in INTEGRATION_STATUS_CREATION_SITES
        for s in integration_status_mutation_sites()
        if s.module != INTEGRATION_STATUS_CHOKEPOINT
    )
