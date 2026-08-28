from uuid import uuid4

from src.services.payment import PaymentService


async def test_plans_list_active(db_session, create_billing_plan):
    service = PaymentService(db_session)
    plan1 = await create_billing_plan(slug="plan-a", sort_order=2)
    plan2 = await create_billing_plan(slug="plan-b", sort_order=1)
    await create_billing_plan(slug="plan-c", is_active=False)

    plans = await service.list_active_plans()
    slugs = [p.slug for p in plans]
    assert plan2.slug in slugs
    assert plan1.slug in slugs
    # Inactive plan excluded.
    assert not any(p.slug.startswith("plan-c") for p in plans if not p.is_active)


async def test_plans_get_by_id(db_session, test_billing_plan):
    service = PaymentService(db_session)
    plan = await service.get_plan_by_id(test_billing_plan.id)
    assert plan is not None
    assert plan.name == "Sprout"


async def test_plans_get_by_id_not_found(db_session):
    service = PaymentService(db_session)
    plan = await service.get_plan_by_id(uuid4())
    assert plan is None


async def test_subscription_get(db_session, create_subscription):
    service = PaymentService(db_session)
    sub = await create_subscription()
    fetched = await service.get_subscription(sub.workspace_id)
    assert fetched is not None
    assert fetched.id == sub.id
    assert fetched.plan is not None


async def test_subscription_get_not_found(db_session):
    service = PaymentService(db_session)
    result = await service.get_subscription(uuid4())
    assert result is None


async def test_payments_list(db_session, create_payment, test_user):
    service = PaymentService(db_session)
    await create_payment(description="Payment 1")
    await create_payment(description="Payment 2")

    payments = await service.list_payments(test_user.workspace_id)
    assert len(payments) >= 2


async def test_payments_list_empty(db_session):
    service = PaymentService(db_session)
    payments = await service.list_payments(uuid4())
    assert payments == []
