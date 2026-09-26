from argparse import Namespace

from scripts.resolve_payment_review import _run

from src.enums.billing import PaymentReviewVerdictEnum


async def test_the_script_dry_runs_refuses_what_the_ledger_contradicts_and_records_the_verdict(
    create_payment,
    hold_payment_for_review,
):
    payment = await hold_payment_for_review(await create_payment(), 2_000, "BYN")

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
