from src.enums.billing import InvoiceStatusEnum
from src.infrastructure.tenancy import bind_workspace, release_workspace
from src.models.billing import Invoice
from src.services.invoice import InvoiceService
from src.utils.time_utils import utcnow


async def _seed_invoice(db, workspace_id, number):
    now = utcnow()
    db.add(
        Invoice(
            workspace_id=workspace_id,
            number=number,
            period_start=now,
            period_end=now,
            line_items=[],
            subtotal=1000,
            credit_applied=0,
            total=1000,
            currency="RUB",
            status=InvoiceStatusEnum.FINALIZED,
            issued_at=now,
        )
    )
    await db.flush()


async def test_the_number_sequence_counts_every_tenants_invoices(db_session, test_user, create_test_user):
    other = await create_test_user()
    now = utcnow()
    prefix = f"INV-{now.year}{now.month:02d}-"
    await _seed_invoice(db_session, other.workspace_id, f"{prefix}0001")
    await _seed_invoice(db_session, other.workspace_id, f"{prefix}0002")

    token = bind_workspace(test_user.workspace_id)
    try:
        nxt = await InvoiceService(db_session)._generate_invoice_number()
    finally:
        release_workspace(token)

    assert nxt == f"{prefix}0003"
