import time

import jwt as jwt_lib
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from src.enums.billing import (
    BillingIntervalEnum,
    PaymentChannelEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.infrastructure.payments.tochka_business import TochkaBusinessProvider
from src.models.billing import Subscription
from src.services.payment import PaymentService


def _signing_keypair() -> tuple[str, object]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    return private_pem, key.public_key()


async def test_a_signed_sbp_webhook_settles_the_period_it_paid_for(
    db_session,
    create_payment,
    test_user,
    test_billing_plan,
    tochka_config,
    monkeypatch,
):
    tochka_config()
    private_pem, public_key = _signing_keypair()
    monkeypatch.setattr(
        "src.infrastructure.payments.tochka_business.PUBLIC_KEY_CACHE",
        {"key": public_key, "fetched_at": time.monotonic()},
    )

    payment = await create_payment(
        provider_transaction_id="qrc-money-path",
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_data={"channel": PaymentChannelEnum.SBP_B2B, "qr_id": "qrc-money-path"},
    )

    token = jwt_lib.encode(
        {
            "webhookType": "incomingSbpB2BPayment",
            "qrcId": "qrc-money-path",
            "amount": "9900.00",
            "customerCode": "300000092",
        },
        private_pem,
        "RS256",
    )
    event = await TochkaBusinessProvider().verify_webhook(token.encode(), {})
    assert event is not None

    await PaymentService(db_session).process_payment_webhook(event, PaymentProviderEnum.TOCHKA_BUSINESS)

    await db_session.refresh(payment)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    subscription = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert subscription.status == SubscriptionStatusEnum.ACTIVE
