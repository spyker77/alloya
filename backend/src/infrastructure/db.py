from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.config import CONFIG
from src.enums.common import EnvironmentEnum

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

engine = create_async_engine(CONFIG.DATABASE_URL, **engine_kwargs)
async_session_maker = async_sessionmaker(engine, autoflush=False, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession]:
    async with async_session_maker() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


db_context = asynccontextmanager(get_db)
