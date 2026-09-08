from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest

from src.config import CONFIG
from src.enums.billing import PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.financial_archive import FinancialArchive
from src.services.financial_review import FinancialReview, collect_financial_review, render_financial_review
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY
from src.taskiq.tasks.billing import financial_review_digest_task
from src.utils.time_utils import utcnow

EXPECTED_SECTIONS = (
    "payments_review",
    "charges_unknown",
    "pending_expired",
    "subscriptions_parked",
    "invariants",
    "wallets",
    "archives_open",
    "phones_suspended",
)


@pytest.mark.breaks_money_specification(
    "the digest exists to report exactly these open obligations, so the fixture must create them"
)
async def test_every_open_obligation_reaches_ops_in_one_digest(
    db_session,
    test_user,
    create_subscription,
    create_payment,
    create_phone_number,
):
    await create_subscription(status=SubscriptionStatusEnum.PAST_DUE, credit_balance=5_000, next_retry_at=None)
    await create_payment(
        provider_transaction_id="flagged", status=PaymentStatusEnum.SUCCEEDED, reconciliation_required=True
    )
    await create_payment(
        provider_transaction_id="unknown",
        status=PaymentStatusEnum.PENDING,
        provider_data={UNKNOWN_OUTCOME_KEY: "timeout"},
    )
    await create_payment(
        provider_transaction_id="stale-qr",
        status=PaymentStatusEnum.PENDING,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_data={"channel": "sbp_b2b"},
        created_at=utcnow() - timedelta(days=10),
    )
    await create_phone_number(
        phone_number="+74950000777",
        source=PhoneNumberSourceEnum.PROVIDER_RENTED,
        status=PhoneNumberStatusEnum.SUSPENDED,
        suspended_until=utcnow() + timedelta(days=20),
    )
    db_session.add(
        FinancialArchive(
            workspace_id=test_user.workspace_id,
            country_code=CountryCodeEnum.RU,
            currency=CurrencyEnum.RUB,
            closed_at=utcnow() - timedelta(days=1),
            retain_until=utcnow() + timedelta(days=365 * 5),
            wallet_balance_minor=5_000,
        )
    )
    await db_session.commit()

    review = await collect_financial_review(db_session, utcnow())
    keys = {section.key for section in review.sections}
    assert set(EXPECTED_SECTIONS) <= keys
    subject, html = render_financial_review(review, utcnow())
    assert str(review.open_items) in subject
    assert "+74950000777" in html
    assert "flagged" not in html and "unknown" not in subject

    with patch("src.taskiq.tasks.billing.send_email", AsyncMock(return_value=True)) as send:
        result = await financial_review_digest_task()

    assert result["sent"] is True and result["sections"] >= len(EXPECTED_SECTIONS)
    send.assert_awaited_once()
    assert send.await_args.kwargs["to"] == CONFIG.EMAIL_OPS


async def test_a_clean_book_sends_ops_nothing():
    with (
        patch("src.taskiq.tasks.billing.collect_financial_review", AsyncMock(return_value=FinancialReview([]))),
        patch("src.taskiq.tasks.billing.send_email", AsyncMock(return_value=True)) as send,
    ):
        result = await financial_review_digest_task()

    assert result == {"status": "success", "open_items": 0, "sections": 0, "sent": False}
    send.assert_not_awaited()
