import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from src.config import CONFIG
from src.models._base import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    # GIN / trigram / tsvector indexes are created as raw DDL (not in Base.metadata) because
    # SQLAlchemy can't model them reliably; without this, autogenerate proposes dropping them on
    # every run. Skip indexes following the manual-index naming convention — name new raw-DDL
    # indexes with a "_trgm" or "_search_vector" suffix to opt them out too.
    return not (type_ == "index" and bool(name) and (name.endswith("_trgm") or name.endswith("_search_vector")))


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emit SQL, no DBAPI needed)."""
    context.configure(
        url=CONFIG.DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connect_args = {"ssl": CONFIG.DATABASE_SSL} if CONFIG.DATABASE_SSL else {}
    connectable = create_async_engine(CONFIG.DATABASE_URL, poolclass=pool.NullPool, connect_args=connect_args)

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
