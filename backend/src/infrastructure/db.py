from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import Result, Select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.config import CONFIG

DB_COMMAND_TIMEOUT_SECONDS = 30

CONNECT_ARGS: dict = {"command_timeout": DB_COMMAND_TIMEOUT_SECONDS}
if CONFIG.DATABASE_SSL:
    CONNECT_ARGS["ssl"] = CONFIG.DATABASE_SSL

engine = create_async_engine(
    CONFIG.DATABASE_URL,
    echo=False,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    pool_timeout=5,
    connect_args=CONNECT_ARGS,
)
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


async def lock_shared_rows(db: AsyncSession, stmt: Select) -> Result:
    return await db.execute(stmt.with_for_update(read=True).execution_options(populate_existing=True))


async def lock_row_keys(db: AsyncSession, stmt: Select) -> Result:
    return await db.execute(stmt.with_for_update(read=True, key_share=True))


async def lock_rows_skipping_locked(db: AsyncSession, stmt: Select, of: type | None = None) -> Result:
    return await db.execute(stmt.with_for_update(of=of, skip_locked=True))


async def lock_and_refresh(db: AsyncSession, stmt: Select, of: type | None = None) -> Result:
    return await db.execute(stmt.with_for_update(of=of).execution_options(populate_existing=True))
