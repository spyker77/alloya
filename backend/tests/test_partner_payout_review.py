from argparse import Namespace
from datetime import UTC, datetime

import time_machine
from scripts.partner_payout_review import _run
from sqlalchemy import select

from src.enums.billing import PaymentStatusEnum
from src.models.billing import PaymentRefund
from src.models.partner import PartnerStatement
from src.models.workspace import Workspace
from src.services.partner import PartnerService


async def test_a_refund_after_the_freeze_is_left_to_the_close_that_reverses_it(
    db_session,
    test_user,
    create_test_user,
    create_payment,
    capsys,
):
    partner = test_user
    referred = await create_test_user()
    (await db_session.get(Workspace, referred.workspace_id)).partner_id = partner.workspace_id
    paid = await create_payment(
        owner=referred,
        amount=100_000_00,
        status=PaymentStatusEnum.SUCCEEDED,
        paid_at=datetime(2027, 3, 20, tzinfo=UTC),
    )
    await db_session.commit()
    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 4, 1, tzinfo=UTC), tick=False):
        await service.close_prior_month(partner.workspace_id)
    paid.refunded_amount = paid.amount
    paid.refunded_at = datetime(2027, 4, 5, tzinfo=UTC)
    db_session.add(
        PaymentRefund(
            payment_id=paid.id,
            amount_minor=paid.amount,
            provider_refund_id=None,
            created_at=datetime(2027, 4, 5, tzinfo=UTC),
        )
    )
    await db_session.commit()

    with time_machine.travel(datetime(2027, 4, 6, tzinfo=UTC), tick=False):
        await _run(Namespace(partner_workspace_id=partner.workspace_id))
    advice = [line.strip() for line in capsys.readouterr().out.splitlines() if line.strip().startswith("REFUND")]
    with time_machine.travel(datetime(2027, 5, 1, tzinfo=UTC), tick=False):
        await service.close_prior_month(partner.workspace_id)
    april = (
        await db_session.execute(
            select(PartnerStatement)
            .where(PartnerStatement.partner_workspace_id == partner.workspace_id)
            .order_by(PartnerStatement.period_start.desc())
            .limit(1)
        )
    ).scalar_one()

    assert april.gross_commission < 0
    assert advice == [
        "REFUND 2027-03 RUB: 100000.00 refunded after the statement froze — pay it as frozen; "
        "the close of the refund's month reverses the commission"
    ]
