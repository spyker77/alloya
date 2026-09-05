from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.infrastructure.db import db_context
from src.models.do_not_call import DoNotCallNumber
from src.utils.phone import normalize_to_e164

DO_NOT_CALL_DETAIL = "Абонент просил больше не звонить — номер исключён из обзвона"

OPT_OUT_REASON_CALLER_REQUEST = "caller_request"


async def record_do_not_call(
    db: AsyncSession,
    workspace_id: UUID,
    phone: str,
    call_id: UUID | None,
    reason: str,
) -> None:
    number = normalize_to_e164(phone)
    await db.execute(
        insert(DoNotCallNumber)
        .values(workspace_id=workspace_id, phone=number, call_id=call_id, reason=reason)
        .on_conflict_do_nothing(constraint="uq_do_not_call_workspace_phone")
    )


async def is_do_not_call(db: AsyncSession, workspace_id: UUID, phone: str) -> bool:
    number = normalize_to_e164(phone)
    result = await db.execute(
        select(DoNotCallNumber.id).where(
            DoNotCallNumber.workspace_id == workspace_id,
            DoNotCallNumber.phone == number,
        )
    )
    return result.scalar_one_or_none() is not None


async def number_opted_out(workspace_id: UUID, phone: str) -> bool:
    async with db_context() as db:
        return await is_do_not_call(db, workspace_id, phone)


async def record_opt_out(workspace_id: UUID, phone: str, call_id: UUID | None, reason: str) -> None:
    async with db_context() as db:
        await record_do_not_call(db, workspace_id, phone, call_id, reason)
        await db.commit()
