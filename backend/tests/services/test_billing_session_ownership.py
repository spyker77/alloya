import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.pool import AsyncAdaptedQueuePool

from src.api.billing import get_billing_overview, get_workspace_trial
from src.api.phone_numbers import balance_runway
from src.enums.billing import SubscriptionStatusEnum
from src.enums.common import WorkspaceRoleEnum
from src.infrastructure.db import db_context
from src.security.auth import ActiveWorkspace
from src.services.billing import can_workspace_make_calls
from src.services.call import CallService
from src.services.dial import NoPhoneNumber, place_outbound_call
from src.services.payment import PaymentService

pytestmark = pytest.mark.parametrize(
    "committed_billing_database",
    [{"pool_size": 1, "max_overflow": 0, "pool_timeout": 1}],
    indirect=True,
)


async def test_pool_fixture_rejects_a_nested_independent_checkout(committed_billing_database):
    assert isinstance(committed_billing_database.pool, AsyncAdaptedQueuePool)
    async with db_context() as owner:
        assert (await owner.execute(select(1))).scalar_one() == 1
        async with db_context() as nested:
            assert nested is not owner
            with pytest.raises(PoolTimeout, match="QueuePool"):
                await nested.execute(select(1))
    async with db_context() as next_request:
        assert (await next_request.execute(select(1))).scalar_one() == 1
    assert committed_billing_database.pool.checkedout() == 0


@pytest.mark.parametrize("trialing", [False, True])
async def test_billing_reads_complete_with_one_connection(
    committed_billing_database,
    committed_billing_world,
    trialing,
):
    workspace_id = committed_billing_world.workspace_id
    ws = ActiveWorkspace(workspace_id, WorkspaceRoleEnum.OWNER)
    if trialing:
        async with db_context() as db:
            subscription = await PaymentService(db).get_subscription(workspace_id)
            subscription.status = SubscriptionStatusEnum.TRIALING
            subscription.trial_granted = True
            subscription.cycle_bundle_seconds_used = 61
            await db.commit()

    async def request():
        async with db_context() as db:
            await db.execute(select(1))
            payment_service = PaymentService(db)
            overview = await get_billing_overview(ws, payment_service)
            trial = await get_workspace_trial(ws, payment_service)
            runway = await balance_runway(ws, db)
            assert overview.calls_admitted is True
            assert overview.monthly_burn_minor == runway.monthly_burn_minor == 0
            assert runway.balance_minor == 10_000_000
            if trialing:
                assert overview.trial is not None
                assert trial["used_minutes"] == overview.trial.used_minutes == 2
                assert trial["remaining_minutes"] == overview.trial.remaining_minutes == 998
            else:
                assert overview.trial is trial is None

    async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
        for _ in range(3):
            requests.create_task(request())
    assert committed_billing_database.pool.checkedout() == 0


async def test_assistant_startup_and_admission_complete_with_one_connection(
    committed_billing_database,
    committed_billing_assistant,
):
    assistant = committed_billing_assistant

    async def request():
        async with db_context() as db:
            await db.execute(select(1))
            config = await CallService(db).load_assistant_config(assistant.id, assistant.workspace_id)
            assert config is not None
            assert config.assistant_id == assistant.id
            assert config.raw_system_prompt == assistant.system_prompt
            assert await can_workspace_make_calls(db, assistant.workspace_id) == (True, "")
            with pytest.raises(NoPhoneNumber):
                await place_outbound_call(
                    db,
                    assistant.workspace_id,
                    "+79991234567",
                    assistant.id,
                    client_reference="pool-regression",
                )

    async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
        for _ in range(3):
            requests.create_task(request())
    assert committed_billing_database.pool.checkedout() == 0
