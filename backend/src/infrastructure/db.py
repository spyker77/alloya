from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import Result, Select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.config import CONFIG
from src.enums.common import EnvironmentEnum

# Per-statement deadline so a *slow* (not dead) PG fails the query instead of
# pinning a pooled connection indefinitely and cascading into pool exhaustion.
DB_COMMAND_TIMEOUT_SECONDS = 30

# Pool tuned for voice-call workloads: pool_timeout=5s fails fast for latency-sensitive calls.
engine_kwargs = {
    "echo": False,
    "pool_pre_ping": True,
    "pool_size": 10,
    "max_overflow": 20,
    "pool_timeout": 5,
}

if CONFIG.ENVIRONMENT == EnvironmentEnum.TEST:
    engine_kwargs["poolclass"] = NullPool
    for key in ["pool_size", "max_overflow", "pool_timeout"]:
        engine_kwargs.pop(key, None)


def _connect_args() -> dict:
    args: dict = {"command_timeout": DB_COMMAND_TIMEOUT_SECONDS}
    if CONFIG.DATABASE_SSL:
        args["ssl"] = CONFIG.DATABASE_SSL
    return {"connect_args": args}


engine = create_async_engine(CONFIG.DATABASE_URL, **engine_kwargs, **_connect_args())
async_session_maker = async_sessionmaker(engine, autoflush=False, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with async_session_maker() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


db_context = asynccontextmanager(get_db)


async def lock_rows(db: AsyncSession, stmt: Select, of: type | None = None) -> Result:
    return await db.execute(stmt.with_for_update(of=of))


async def lock_rows_skipping_locked(db: AsyncSession, stmt: Select, of: type | None = None) -> Result:
    return await db.execute(stmt.with_for_update(of=of, skip_locked=True))


async def lock_and_refresh(db: AsyncSession, stmt: Select, of: type | None = None) -> Result:
    return await db.execute(stmt.with_for_update(of=of).execution_options(populate_existing=True))
