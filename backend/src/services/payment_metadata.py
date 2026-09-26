import re
from uuid import UUID

from sqlalchemy import and_, func

from src.models.billing import Payment
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY

RENTAL_COMPENSATION_PENDING_KEY = "rental_compensation_pending"
PARTNER_ATTRIBUTION_CAPTURED_KEY = "partner_attribution_captured"
PAYMENT_REVIEW_VERDICT_KEY = "review_verdict"
PAYMENT_REVIEW_REFERENCE_KEY = "review_reference"
FINANCIAL_REVIEW_ERRORS = frozenset({"amount_currency_mismatch", "plan_price_mismatch", "plan_not_found"})
FINANCIAL_METADATA_KEYS = frozenset(
    {
        PARTNER_ATTRIBUTION_CAPTURED_KEY,
        PAYMENT_REVIEW_VERDICT_KEY,
        PAYMENT_REVIEW_REFERENCE_KEY,
        "workspace_id",
        "payment_id",
        "plan_id",
        "channel",
        "status",
        "transaction_id",
        "provider_receipt_id",
        "invoice_id",
        "invoice_number",
        "document_id",
        "document_number",
        "qr_id",
        "order_ref",
        "tracking_id",
        "refund_id",
        "credit_applied",
        "credit_refunded",
        "expected_amount",
        "expected_currency",
        "received_amount",
        "amount_paid",
        "amount_inferred_from_invoice",
        "received_currency",
        "expected",
        "charged",
    }
)
FINANCIAL_ERROR_KEYS = frozenset({"error", "reconcile_reason"})
ERROR_CODE_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,127}\Z")


def awaiting_payment_review(data: dict) -> bool:
    return data.get("error") in FINANCIAL_REVIEW_ERRORS and data.get(PAYMENT_REVIEW_VERDICT_KEY) is None


def awaiting_payment_review_expression():
    return func.coalesce(
        and_(
            Payment.provider_data["error"].as_string().in_(FINANCIAL_REVIEW_ERRORS),
            Payment.provider_data[PAYMENT_REVIEW_VERDICT_KEY].as_string().is_(None),
        ),
        False,
    )


def retain_financial_metadata(data: dict) -> dict:
    retained = {
        key: value
        for key, value in data.items()
        if key in FINANCIAL_METADATA_KEYS and (value is None or isinstance(value, (str, int, float, bool)))
    }
    for key in FINANCIAL_ERROR_KEYS:
        value = data.get(key)
        if value is not None:
            retained[key] = (
                value if isinstance(value, str) and ERROR_CODE_PATTERN.fullmatch(value) else "provider_error"
            )
    if data.get(UNKNOWN_OUTCOME_KEY) is not None:
        retained[UNKNOWN_OUTCOME_KEY] = True
    pending = data.get(RENTAL_COMPENSATION_PENDING_KEY)
    if isinstance(pending, dict):
        reservations = {}
        for phone_id, amount in pending.items():
            if not isinstance(phone_id, str) or type(amount) is not int or not 0 < amount <= 9_223_372_036_854_775_807:
                continue
            try:
                reservations[str(UUID(phone_id))] = amount
            except ValueError:
                continue
        if reservations:
            retained[RENTAL_COMPENSATION_PENDING_KEY] = reservations
    return retained
