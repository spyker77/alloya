import logging
from argparse import Namespace

from scripts.resolve_payment_review import _run

from src.enums.billing import PaymentReviewVerdictEnum


async def test_the_script_dry_runs_refuses_what_the_ledger_contradicts_and_records_the_verdict(
    create_payment,
    hold_payment_for_review,
    db_session,
    caplog,
):
    caplog.set_level(logging.INFO, logger="resolve_payment_review")
    payment = await hold_payment_for_review(await create_payment(), 2_000, "BYN")
    payment.provider_data = {**payment.provider_data, "card_token": "secret-card-token", "payment_url": "secret-url"}
    await db_session.flush()

    def args(dry_run: bool, refund_id: str) -> Namespace:
        return Namespace(
            payment_id=payment.id,
            verdict=PaymentReviewVerdictEnum.REFUNDED,
            refund_id=refund_id,
            reference="ticket-13",
            dry_run=dry_run,
        )

    codes = [await _run(args(True, "")), await _run(args(False, "")), await _run(args(False, "cp-refund-script"))]

    assert codes == [0, 3, 0]
    assert (payment.refunded_amount, payment.provider_data["review_verdict"]) == (2_000, "refunded")
    assert "secret-card-token" not in caplog.text
    assert "secret-url" not in caplog.text
