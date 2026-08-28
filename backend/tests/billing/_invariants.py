from sqlalchemy.ext.asyncio import AsyncSession

from src.services.billing_invariants import billing_violations


async def assert_billing_holds(db: AsyncSession, workspace_id) -> None:
    violations = await billing_violations(db, workspace_id)

    assert violations == []
