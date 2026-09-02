from uuid import uuid4

import sqlalchemy

from src.enums.billing import (
    LegalEntityProfileStatusEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
)
from src.enums.common import CurrencyEnum
from src.models.billing import Payment


async def test_request_invoice_without_profile_returns_400(test_client, auth_headers, test_user):
    response = await test_client.post("/workspace/request-invoice", headers=auth_headers, json={})
    assert response.status_code == 400
    assert "реквизиты" in response.json()["error"]["message"]


async def test_request_invoice_manual_fallback_without_plan_id_flips_to_invoice_requested(
    test_client,
    auth_headers,
    test_user,
    db_session,
    create_legal_entity_profile,
):
    profile = await create_legal_entity_profile()
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={},  # no plan_id → manual path
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value
    assert body["invoice_requested_at"] is not None

    await db_session.refresh(profile)
    assert profile.status == LegalEntityProfileStatusEnum.INVOICE_REQUESTED


async def test_request_invoice_manual_fallback_without_tbank_config_uses_manual_path(
    test_client,
    auth_headers,
    test_user,
    db_session,
    monkeypatch,
    test_billing_plan,
    create_legal_entity_profile,
):
    monkeypatch.setattr("src.config.CONFIG.TBANK_BUSINESS_API_TOKEN", "")
    await create_legal_entity_profile()
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == LegalEntityProfileStatusEnum.INVOICE_REQUESTED.value


async def test_request_invoice_automated_path_creates_payment_and_calls_t_api(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "tbk_uuid_abc"})

    profile = await create_legal_entity_profile()
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == LegalEntityProfileStatusEnum.INVOICED.value
    assert body["invoice_number"] is not None

    # Verify T-API was called with the right payload shape.
    assert len(captured["requests"]) == 1
    t_api_payload = captured["requests"][0]["body"]
    assert t_api_payload["payer"]["inn"] == "7712345678"
    assert t_api_payload["payer"]["kpp"] == "770101001"
    assert t_api_payload["payer"]["name"] == "ООО Тест"
    assert t_api_payload["items"][0]["amount"] == test_billing_plan.monthly_price / 100
    assert captured["requests"][0]["headers"]["authorization"] == "Bearer tbk_test_token"

    await db_session.refresh(profile)
    invoice_number = profile.invoice_number
    assert invoice_number is not None
    assert len(invoice_number) >= 12 and invoice_number.isdigit()

    payment_row = await db_session.execute(
        sqlalchemy.select(Payment).where(
            Payment.provider_transaction_id == "tbk_uuid_abc",  # T-Bank's invoiceId UUID
            Payment.payment_provider == PaymentProviderEnum.TBANK_BUSINESS,
        )
    )
    payment = payment_row.scalar_one()
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.amount == test_billing_plan.monthly_price
    assert payment.plan_id == test_billing_plan.id
    # provider_data should preserve the customer-facing invoice number for ops/UI.
    assert payment.provider_data is not None
    assert payment.provider_data["invoice_number"] == invoice_number


async def test_request_invoice_marks_payment_failed_on_t_api_failure(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"message": "invalid payer.inn"}, status=422)

    await create_legal_entity_profile()
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 400
    detail = response.json()["error"]["message"]
    assert detail == "Банк не смог выставить счёт. Проверьте реквизиты и повторите попытку"
    assert "invalid payer.inn" not in detail

    payments = await db_session.execute(
        sqlalchemy.select(Payment).where(
            Payment.workspace_id == test_user.workspace_id,
            Payment.payment_provider == PaymentProviderEnum.TBANK_BUSINESS,
        )
    )
    payment = payments.scalar_one()
    assert payment.status == PaymentStatusEnum.FAILED
    assert payment.provider_data["error"]


async def test_request_invoice_blocked_when_subscription_already_active(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_subscription,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    await create_legal_entity_profile()
    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 400
    assert "активная подписка" in response.json()["error"]["message"].lower()


async def test_request_invoice_blocks_yearly_for_zero_priced_plan(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    create_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    free_plan = await create_billing_plan(
        name="Misconfigured",
        slug=f"misc-{uuid4().hex[:8]}",
        tier="sprout",
        monthly_price=990_000,
        yearly_price=0,  # someone forgot to set this
    )
    await create_legal_entity_profile()
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(free_plan.id), "billing_interval": "yearly"},
    )

    assert response.status_code == 400
    assert "бесплатн" in response.json()["error"]["message"].lower()


async def test_request_invoice_debounce_returns_existing_payment_on_double_click(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "tbk_uuid_first"})

    await create_legal_entity_profile()
    await db_session.commit()

    # First click → real issuance.
    r1 = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )
    assert r1.status_code == 200
    assert len(captured["requests"]) == 1

    # Second click within debounce → no second T-API call.
    r2 = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )
    assert r2.status_code == 200
    assert len(captured["requests"]) == 1, "debounce should have suppressed the second T-API call"

    # Both responses point to the same invoice_number.
    assert r1.json()["invoice_number"] == r2.json()["invoice_number"]


async def test_request_invoice_rejects_incomplete_profile(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    # Intentionally bad input: factory then blank out entity_name on the model
    # to mimic an incomplete profile that escaped upsert validation.
    profile = await create_legal_entity_profile(legal_address="x")
    profile.entity_name = ""
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 400
    msg = response.json()["error"]["message"].lower()
    assert "обязательных" in msg or "название" in msg


async def test_request_invoice_requires_owner_role(
    test_client,
    create_auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    await create_legal_entity_profile()
    await db_session.commit()

    # Create a member-level user in the same workspace
    headers = await create_auth_headers(workspace_role="member")

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 403


async def test_request_invoice_rejects_non_rub_plan(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    create_billing_plan,
    create_legal_entity_profile,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"invoiceId": "wont-be-called"})

    byn_plan = await create_billing_plan(
        name="BYN Plan",
        slug=f"byn-{uuid4().hex[:8]}",
        tier="sprout",
        monthly_price=300_000,
        currency=CurrencyEnum.BYN,
    )
    await create_legal_entity_profile()
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-invoice",
        headers=auth_headers,
        json={"plan_id": str(byn_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 400
    assert "рубл" in response.json()["error"]["message"].lower()
