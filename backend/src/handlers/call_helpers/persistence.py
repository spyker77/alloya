from sqlalchemy import case, update

from src.enums.telephony import CALL_TERMINAL_STATUSES
from src.infrastructure.db import db_context
from src.models.call import Call

# Columns Postgres generates or SQLAlchemy manages — never write these back from the in-memory object.
# search_vector is a GENERATED column: emitting it crashes the call (asyncpg GeneratedAlwaysError).
CALL_MANAGED_COLUMNS = frozenset({"id", "search_vector", "created_at", "updated_at"})
CALL_TERMINAL_COLUMNS = frozenset({"status", "end_call_reason", "ended_at"})
CALL_PERSIST_COLUMNS: tuple[str, ...] = tuple(
    c.name for c in Call.__table__.columns if c.name not in CALL_MANAGED_COLUMNS
)


async def persist_call_record(call: Call) -> None:
    already_terminal = Call.status.in_(tuple(CALL_TERMINAL_STATUSES))
    values = {
        name: case((already_terminal, getattr(Call, name)), else_=getattr(call, name))
        if name in CALL_TERMINAL_COLUMNS
        else getattr(call, name)
        for name in CALL_PERSIST_COLUMNS
    }
    async with db_context() as db:
        await db.execute(
            update(Call).where(Call.id == call.id).values(values),
            execution_options={"synchronize_session": False},
        )
        await db.commit()
