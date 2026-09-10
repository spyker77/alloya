from datetime import datetime
from uuid import UUID

from sqlalchemy import Integer, cast, func, literal, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from src.enums.telephony import CallStatusEnum, EndCallReasonEnum
from src.models.call import Call
from src.services.webhook import kick_webhook_dispatch
from src.utils.time_utils import utcnow


def elapsed_call_seconds(ended_at: datetime) -> ColumnElement[int]:
    elapsed = func.floor(func.extract("epoch", literal(ended_at) - Call.started_at))
    return cast(func.coalesce(func.greatest(elapsed, 0), 0), Integer)


async def terminalize_call(
    db: AsyncSession,
    call_id: UUID,
    status: CallStatusEnum,
    end_call_reason: EndCallReasonEnum,
) -> bool:
    ended_at = utcnow()
    result = await db.execute(
        update(Call)
        .where(Call.id == call_id, Call.status == CallStatusEnum.PROCESSING)
        .values(
            status=status,
            ended_at=ended_at,
            end_call_reason=end_call_reason,
            duration=elapsed_call_seconds(ended_at),
        )
    )
    await db.commit()
    if result.rowcount == 1:
        await kick_webhook_dispatch()
    return result.rowcount == 1


async def claim_call_for_dialing(db: AsyncSession, call_id: UUID) -> bool:
    result = await db.execute(
        update(Call)
        .where(Call.id == call_id, Call.status.in_((CallStatusEnum.QUEUED, CallStatusEnum.PROCESSING)))
        .values(status=CallStatusEnum.PROCESSING)
    )
    await db.commit()
    return result.rowcount == 1


async def cancel_pending_call(db: AsyncSession, call_id: UUID) -> bool:
    result = await db.execute(
        update(Call)
        .where(Call.id == call_id, Call.status.in_((CallStatusEnum.QUEUED, CallStatusEnum.SCHEDULED)))
        .values(status=CallStatusEnum.CANCELLED)
    )
    await db.commit()
    if result.rowcount == 1:
        await kick_webhook_dispatch()
    return result.rowcount == 1
