from datetime import timedelta
from uuid import uuid4

from src.enums.billing import PaymentProviderEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.models.billing import Payment
from src.models.workspace import Workspace
from src.utils.time_utils import utcnow


async def make_workspace(
    db,
    name,
    partner_id=None,
    created_at=None,
    currency=CurrencyEnum.RUB,
    enrolled_days_ago=None,
):
    kwargs = {
        "name": name,
        "slug": f"{name.lower()}-{uuid4().hex[:8]}",
        "partner_id": partner_id,
        "billing_currency": currency,
    }
    if created_at is not None:
        kwargs["created_at"] = created_at
    if enrolled_days_ago is not None:
        kwargs["referral_code"] = f"REF{uuid4().hex[:9].upper()}"
        kwargs["partner_enrolled_at"] = utcnow() - timedelta(days=enrolled_days_ago)
    ws = Workspace(**kwargs)
    db.add(ws)
    await db.flush()
    return ws


async def add_payment(
    db,
    workspace_id,
    amount,
    status=PaymentStatusEnum.SUCCEEDED,
    paid_at=None,
    currency=CurrencyEnum.RUB,
):
    db.add(
        Payment(
            amount=amount,
            currency=currency,
            status=status,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            paid_at=paid_at or utcnow(),
            workspace_id=workspace_id,
        )
    )
    await db.flush()
