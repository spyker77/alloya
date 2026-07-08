from sqlalchemy import update

from src.infrastructure.db import db_context
from src.models.call import Call

# Columns Postgres generates or SQLAlchemy manages — never write these back from the in-memory object.
# search_vector is a GENERATED column: emitting it crashes the call (asyncpg GeneratedAlwaysError).
CALL_MANAGED_COLUMNS = frozenset({"id", "search_vector", "created_at", "updated_at"})
CALL_PERSIST_COLUMNS: tuple[str, ...] = tuple(
    c.name for c in Call.__table__.columns if c.name not in CALL_MANAGED_COLUMNS
)


async def persist_call_record(call: Call) -> None:
    async with db_context() as db:
        await db.execute(
            update(Call).where(Call.id == call.id).values({name: getattr(call, name) for name in CALL_PERSIST_COLUMNS}),
            execution_options={"synchronize_session": False},
        )
        await db.commit()
