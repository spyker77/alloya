from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from src.models.billing import Subscription

CREDIT_MIGRATION = (
    ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic")).get_revision("c2f7a9d41e60").module
)


def _upgrade(connection):
    with Operations.context(MigrationContext.configure(connection)):
        CREDIT_MIGRATION.upgrade()


def _downgrade(connection):
    with Operations.context(MigrationContext.configure(connection)):
        CREDIT_MIGRATION.downgrade()


@asynccontextmanager
async def _pre_credit_subscription(session):
    sandbox = await session.begin_nested()
    try:
        connection = await session.connection()
        await connection.execute(
            text(
                "CREATE TEMP TABLE subscriptions ("
                "id integer PRIMARY KEY, cycle_bundle_seconds_used integer NOT NULL DEFAULT 0, "
                "CONSTRAINT ck_subscriptions_cycle_bundle_seconds_nonneg CHECK (cycle_bundle_seconds_used >= 0))"
            )
        )
        await connection.execute(text("INSERT INTO subscriptions VALUES (1, 120)"))
        yield connection
    finally:
        await sandbox.rollback()


async def _refused_sql(connection, statement, sqlstate):
    with pytest.raises(DBAPIError) as failure:
        async with connection.begin_nested():
            await connection.execute(text(statement))
    assert failure.value.orig.sqlstate == sqlstate


async def test_upgrade_adds_zero_credit_without_changing_consumption(db_session):
    async with _pre_credit_subscription(db_session) as connection:
        assert await connection.scalar(text("SELECT cycle_bundle_seconds_used FROM subscriptions")) == 120
        await connection.run_sync(_upgrade)
        assert await connection.scalar(select(Subscription.cycle_bundle_seconds_used)) == 120
        assert await connection.scalar(select(Subscription.cycle_bundle_credit_seconds)) == 0


async def test_nonzero_credit_refuses_downgrade_without_changing_either_counter(db_session):
    async with _pre_credit_subscription(db_session) as connection:
        await connection.run_sync(_upgrade)
        await connection.execute(text("UPDATE subscriptions SET cycle_bundle_credit_seconds = 15000"))

        with pytest.raises(DBAPIError, match="Cycle allowance credit exists"):
            async with connection.begin_nested():
                await connection.run_sync(_downgrade)

        assert await connection.scalar(select(Subscription.cycle_bundle_seconds_used)) == 120
        assert await connection.scalar(select(Subscription.cycle_bundle_credit_seconds)) == 15_000


async def test_zero_credit_allows_paired_schema_rollback_and_upgrade(db_session):
    async with _pre_credit_subscription(db_session) as connection:
        await connection.run_sync(_upgrade)
        assert await connection.scalar(select(Subscription.cycle_bundle_credit_seconds)) == 0
        await _refused_sql(connection, "UPDATE subscriptions SET cycle_bundle_credit_seconds = -1", "23514")

        await connection.run_sync(_downgrade)
        assert await connection.scalar(text("SELECT cycle_bundle_seconds_used FROM subscriptions")) == 120
        await connection.execute(text("UPDATE subscriptions SET cycle_bundle_seconds_used = 180 WHERE id = 1"))
        await _refused_sql(connection, "SELECT cycle_bundle_credit_seconds FROM subscriptions", "42703")

        await connection.run_sync(_upgrade)
        assert await connection.scalar(select(Subscription.cycle_bundle_seconds_used)) == 180
        assert await connection.scalar(select(Subscription.cycle_bundle_credit_seconds)) == 0
        await _refused_sql(connection, "UPDATE subscriptions SET cycle_bundle_seconds_used = -1", "23514")
