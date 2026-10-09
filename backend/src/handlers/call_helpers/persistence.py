from uuid import UUID

from sqlalchemy import Case, and_, case, delete, exists, literal, or_, select, update
from sqlalchemy.sql.elements import ColumnElement

from src.enums.compliance import ExternalObjectKindEnum
from src.enums.telephony import CALL_TERMINAL_STATUSES, CallSessionStatusEnum
from src.infrastructure.db import db_context, lock_rows
from src.models.call import Call
from src.models.call_session import CallSession
from src.models.pending_external_deletion import PendingExternalDeletion
from src.models.workspace import Workspace

CALL_MANAGED_COLUMNS = frozenset(
    {
        "id",
        "search_vector",
        "created_at",
        "updated_at",
        "turn_tape",
        "client_reference",
        "dial_request",
        "recording_key",
        "recording_peaks",
        "recording_duration",
    }
)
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


async def persist_recording(call: Call, key: str, peaks: list[float], duration: float) -> bool:
    async with db_context() as db:
        workspace = await lock_rows(db, select(Workspace).where(Workspace.id == call.workspace_id), Workspace)
        if workspace.scalar_one_or_none() is None:
            return False
        adopted = (
            await db.execute(
                update(Call)
                .where(
                    Call.id == call.id,
                    Call.workspace_id == call.workspace_id,
                    or_(
                        Call.recording_key == key,
                        and_(
                            Call.recording_key.is_(None),
                            exists().where(
                                CallSession.call_id == Call.id,
                                CallSession.workspace_id == Call.workspace_id,
                                CallSession.ended_at.is_(None),
                                CallSession.status.in_(
                                    (
                                        CallSessionStatusEnum.CONNECTING,
                                        CallSessionStatusEnum.ACTIVE,
                                    )
                                ),
                            ),
                        ),
                    ),
                )
                .values(recording_key=key, recording_peaks=peaks, recording_duration=duration)
                .returning(Call.id),
                execution_options={"synchronize_session": False},
            )
        ).scalar_one_or_none()
        if adopted is not None:
            await db.execute(
                delete(PendingExternalDeletion).where(
                    PendingExternalDeletion.kind == ExternalObjectKindEnum.STORAGE_OBJECT,
                    PendingExternalDeletion.reference == key,
                )
            )
        await db.commit()
    return adopted is not None
