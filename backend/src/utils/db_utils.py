from typing import Any

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession


def local_ts(column: ColumnElement, tz: str) -> ColumnElement:
    # A timestamptz column AT TIME ZONE tz → the LOCAL wall-clock (a naive timestamp), so day/hour buckets and
    # local-day range filters land on the local calendar, not UTC. `tz` explicit → per-workspace tz is a param later.
    return func.timezone(tz, column)


async def paginate(
    db: AsyncSession,
    query: Select[Any],
    page: int = 1,
    page_size: int = 10,
) -> tuple[list, int]:
    # Strip ordering from the count subquery for efficiency.
    count_q = select(func.count()).select_from(query.order_by(None).subquery())
    total = (await db.execute(count_q)).scalar() or 0

    paginated = query.offset((page - 1) * page_size).limit(page_size)
    items = list((await db.execute(paginated)).scalars().all())

    return items, total
