from sqlalchemy import func, select, text

from src.infrastructure.db import async_session_maker
from src.models._base import Base
from tests.conftest import PAYMENT_REFERENCE_SEQUENCE, empty_committed_schema


async def populated_tables(admin_engine, schema: str) -> list[str]:
    async with admin_engine.connect() as connection:
        return [
            table.name
            for table in Base.metadata.sorted_tables
            if await connection.scalar(text(f'SELECT count(*) FROM "{schema}"."{table.name}"'))
        ]


async def test_the_cleaner_empties_every_table_and_rewinds_the_payment_reference(
    committed_billing_world,
    committed_billing_schema,
):
    schema, admin_engine = committed_billing_schema
    async with async_session_maker() as session:
        first_reference = await session.scalar(select(func.nextval(PAYMENT_REFERENCE_SEQUENCE.name)))
    assert first_reference == PAYMENT_REFERENCE_SEQUENCE.start
    assert await populated_tables(admin_engine, schema)

    await empty_committed_schema(admin_engine, schema)

    assert await populated_tables(admin_engine, schema) == []
    async with async_session_maker() as session:
        assert await session.scalar(select(func.nextval(PAYMENT_REFERENCE_SEQUENCE.name))) == first_reference
