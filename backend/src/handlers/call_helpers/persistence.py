from uuid import UUID

from sqlalchemy import Case, case, literal, update
from sqlalchemy.sql.elements import ColumnElement

from src.enums.telephony import CALL_TERMINAL_STATUSES
from src.infrastructure.db import db_context
from src.models.call import Call

CALL_MANAGED_COLUMNS = frozenset({"id", "search_vector", "created_at", "updated_at", "turn_tape"})
CALL_TERMINAL_COLUMNS = frozenset({"status", "end_call_reason", "ended_at"})
CALL_PERSIST_COLUMNS: tuple[str, ...] = tuple(
    c.name for c in Call.__table__.columns if c.name not in CALL_MANAGED_COLUMNS
)


def terminal_guarded_value(already_terminal: ColumnElement[bool], name: str, value: object) -> Case:
    column = Call.__table__.c[name]
    return case((already_terminal, column), else_=literal(value, column.type))


async def persist_call_record(call: Call) -> None:
    already_terminal = Call.status.in_(tuple(CALL_TERMINAL_STATUSES))
    values = {
        name: terminal_guarded_value(already_terminal, name, getattr(call, name))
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


async def persist_turn_tape(call_id: UUID, tape: list[dict]) -> None:
    async with db_context() as db:
        await db.execute(
            update(Call).where(Call.id == call_id).values(turn_tape=tape),
            execution_options={"synchronize_session": False},
        )
        await db.commit()
