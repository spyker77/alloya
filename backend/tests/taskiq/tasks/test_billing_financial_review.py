from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from src.config import CONFIG
from src.enums.billing import PaymentProviderEnum, PaymentReviewVerdictEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum
from src.enums.telephony import PhoneNumberSourceEnum, PhoneNumberStatusEnum
from src.models.financial_archive import FinancialArchive
from src.services.email import send_financial_review_email
from src.services.financial_review import ROW_LIMIT, FinancialReview, ReviewSection, collect_financial_review
from src.services.payment import PaymentService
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
    mock_send_email,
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
    result = await financial_review_digest_task()

    assert result["sent"] is True and result["sections"] >= len(EXPECTED_SECTIONS)
    mock_send_email.assert_awaited_once()
    delivery = mock_send_email.await_args.kwargs
    assert delivery["to"] == CONFIG.EMAIL_OPS
    assert str(review.open_items) in delivery["subject"]
    delivered_html = delivery["html"]
    assert "+74950000777" in delivered_html
    assert "flagged" not in delivered_html and "unknown" not in delivery["subject"]
    assert delivered_html.count('<html lang="ru"') == 1
    assert delivered_html.count('class="card"') == 1
    assert f"Требуют внимания: {review.open_items}" in delivered_html


async def test_a_payment_held_for_review_is_listed_until_its_verdict(
    db_session,
    create_payment,
    hold_payment_for_review,
):
    payment = await hold_payment_for_review(await create_payment(), 2_000, "BYN")

    async def listed() -> dict[str, int]:
        review = await collect_financial_review(db_session, utcnow())
        return {section.key: section.total for section in review.sections if section.key.startswith("payments_")}

    before = await listed()
    await PaymentService(db_session).resolve_payment_review(
        payment.id,
        PaymentReviewVerdictEnum.REFUNDED,
        "cp-refund-digest",
        "ticket-12",
    )

    assert before == {"payments_awaiting_verdict": 1}
    assert await listed() == {}


async def test_a_clean_book_sends_ops_nothing(mock_send_email):
    with patch("src.taskiq.tasks.billing.collect_financial_review", AsyncMock(return_value=FinancialReview([]))):
        result = await financial_review_digest_task()

    assert result == {"status": "success", "open_items": 0, "sections": 0, "sent": False}
    mock_send_email.assert_not_awaited()


async def test_financial_digest_preserves_counts_escaping_utc_and_submission_outcome(mock_send_email):
    now = datetime(2026, 9, 14, 9, 45, tzinfo=timezone(timedelta(hours=3)))
    for total, listed in ((1, 1), (2, 2), (5, 5), (21, ROW_LIMIT), (3, 0)):
        rows = [f"partner-{index} <script>untrusted</script>" for index in range(listed)]
        review = FinancialReview([ReviewSection("partners_stalled", "Партнёры <test>", total, rows)])
        for accepted in (True, False):
            mock_send_email.reset_mock()
            mock_send_email.return_value = accepted
            assert await send_financial_review_email("ops@example.com", review, now) is accepted
            mock_send_email.assert_awaited_once()
            delivery = mock_send_email.await_args.kwargs
            assert delivery["subject"] == f"[аллоя ops] Финансовая сверка: {total}"
            assert delivery["to"] == "ops@example.com"
            html = delivery["html"]
            assert html.count('class="card"') == 1
            assert f"Требуют внимания: {total}" in html
            assert "14 сентября 2026, 06:45 UTC" in html
            assert "Партнёры &lt;test&gt;" in html and "<test>" not in html
            assert html.count("<li>") == listed
            assert "<script>" not in html
            assert html.count("&lt;script&gt;untrusted&lt;/script&gt;") == listed
            assert (f"Показано {listed} из {total}" in html) == (0 < listed < total)
            assert ("<ul" in html) == bool(listed)
            assert "legal/financial-retention-runbook.md" in html
            assert "legal/wire-refund-runbook.md" in html
