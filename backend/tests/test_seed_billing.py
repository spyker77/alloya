from scripts.seed import seed_billing_data
from sqlalchemy import select

from src.enums.billing import PaymentStatusEnum
from src.models.billing import Invoice, Payment, Subscription
from src.services.billing_invariants import billing_violations


async def test_the_demo_money_history_satisfies_the_billing_invariants(db_session, test_user):
    await db_session.execute(Subscription.__table__.delete().where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()

    await seed_billing_data(db_session, test_user.workspace_id)

    payments = list(
        (await db_session.execute(select(Payment).where(Payment.workspace_id == test_user.workspace_id))).scalars()
    )
    invoices = list(
        (await db_session.execute(select(Invoice).where(Invoice.workspace_id == test_user.workspace_id))).scalars()
    )
    funded = [p for p in payments if p.status is PaymentStatusEnum.SUCCEEDED]

    assert len(payments) == 4 and len(funded) == 3
    assert all(p.plan_id is not None and p.billing_interval is not None for p in payments)
    assert all(p.received_amount == p.amount and p.service_period_start is not None for p in funded)
    assert {i.payment_id for i in invoices} == {p.id for p in funded}
    assert await billing_violations(db_session, test_user.workspace_id) == []
