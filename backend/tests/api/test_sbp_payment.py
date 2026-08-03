import httpx2
import sqlalchemy
from sqlalchemy import select

import src.infrastructure.dadata as dadata_module
from src.enums.billing import PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum
from src.models.billing import Payment
from src.models.workspace import Workspace


async def test_request_sbp_payment_happy_path(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(
        PaymentProviderEnum.TBANK_BUSINESS,
        {"qrId": "sbp_uuid_xyz", "payload": "https://qr.nspk.ru/AS123XYZ"},
    )

    response = await test_client.post(
        "/workspace/request-sbp-payment",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["qr_id"] == "sbp_uuid_xyz"
    assert body["deeplink"] == "https://qr.nspk.ru/AS123XYZ"
    assert body["amount"] == test_billing_plan.monthly_price
    assert body["expires_in_seconds"] == 86400

    # T-API was called once with the SBP endpoint
    assert len(captured["requests"]) == 1
    assert "/v1/b2b/qr/onetime" in captured["requests"][0]["url"]
    payload = captured["requests"][0]["body"]
    assert payload["sum"] == test_billing_plan.monthly_price / 100

    # Payment row created with SBP-specific provider_data
    payment_q = await db_session.execute(
        sqlalchemy.select(Payment).where(
            Payment.provider_transaction_id == "sbp_uuid_xyz",
            Payment.payment_provider == PaymentProviderEnum.TBANK_BUSINESS,
        )
    )
    payment = payment_q.scalar_one()
    assert payment.status == PaymentStatusEnum.PENDING
    assert payment.provider_data["channel"] == "sbp_b2b"
    assert payment.provider_data["deeplink"] == "https://qr.nspk.ru/AS123XYZ"


async def test_request_sbp_payment_debounce_returns_existing_qr_on_double_click(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    tbank_config,
):
    tbank_config()
    captured = patch_wire_provider(
        PaymentProviderEnum.TBANK_BUSINESS,
        {"qrId": "sbp_uuid_first", "payload": "https://qr.nspk.ru/FIRST"},
    )

    body = {"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"}

    r1 = await test_client.post("/workspace/request-sbp-payment", headers=auth_headers, json=body)
    assert r1.status_code == 200
    assert len(captured["requests"]) == 1

    # Second click within debounce → no second T-API call, same QR returned.
    r2 = await test_client.post("/workspace/request-sbp-payment", headers=auth_headers, json=body)
    assert r2.status_code == 200
    assert len(captured["requests"]) == 1, "debounce should have suppressed the second T-API call"
    assert r1.json()["payment_id"] == r2.json()["payment_id"]
    assert r1.json()["deeplink"] == r2.json()["deeplink"]


async def test_request_sbp_payment_returns_503_without_creds(
    test_client,
    auth_headers,
    test_user,
    monkeypatch,
    test_billing_plan,
):
    monkeypatch.setattr("src.config.CONFIG.TBANK_BUSINESS_API_TOKEN", "")

    response = await test_client.post(
        "/workspace/request-sbp-payment",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 503
    assert "СБП" in response.json()["error"]["message"]


async def test_request_sbp_payment_blocked_when_active_subscription(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    create_subscription,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"qrId": "wont-be-called", "payload": "x"})

    await create_subscription(status=SubscriptionStatusEnum.ACTIVE)
    await db_session.commit()

    response = await test_client.post(
        "/workspace/request-sbp-payment",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 400
    assert "активная подписка" in response.json()["error"]["message"].lower()


async def test_request_sbp_payment_marks_payment_failed_on_t_api_failure(
    test_client,
    auth_headers,
    test_user,
    db_session,
    patch_wire_provider,
    test_billing_plan,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"message": "invalid amount"}, status=422)

    response = await test_client.post(
        "/workspace/request-sbp-payment",
        headers=auth_headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 400

    payments_q = await db_session.execute(
        sqlalchemy.select(Payment).where(
            Payment.workspace_id == test_user.workspace_id,
            Payment.payment_provider == PaymentProviderEnum.TBANK_BUSINESS,
        )
    )
    payment = payments_q.scalar_one()
    assert payment.status == PaymentStatusEnum.FAILED
    assert payment.provider_data["error"]


async def test_request_sbp_payment_requires_owner_role(
    test_client,
    create_auth_headers,
    test_user,
    patch_wire_provider,
    test_billing_plan,
    tbank_config,
):
    tbank_config()
    patch_wire_provider(PaymentProviderEnum.TBANK_BUSINESS, {"qrId": "x", "payload": "y"})

    headers = await create_auth_headers(workspace_role="member")

    response = await test_client.post(
        "/workspace/request-sbp-payment",
        headers=headers,
        json={"plan_id": str(test_billing_plan.id), "billing_interval": "monthly"},
    )

    assert response.status_code == 403


async def test_legal_entity_lookup_returns_normalized_dadata_data(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.DADATA_API_KEY", "test-dadata-key")

    async def fake_post(payload):
        return {
            "suggestions": [
                {
                    "value": 'ООО "МОТОРИКА"',
                    "data": {
                        "inn": "7719402047",
                        "kpp": "772301001",
                        "ogrn": "1157746078984",
                        "name": {
                            "short_with_opf": 'ООО "МОТОРИКА"',
                            "full_with_opf": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "МОТОРИКА"',
                        },
                        "address": {
                            "value": "г Москва, Волгоградский пр-кт, д 42 к 5",
                            "unrestricted_value": "109316, г Москва, Волгоградский пр-кт, д 42 к 5",
                        },
                        "opf": {"code": "12300", "short": "ООО"},
                        "state": {"status": "ACTIVE"},
                    },
                }
            ]
        }

    monkeypatch.setattr(dadata_module, "_post", fake_post)

    response = await test_client.post(
        "/workspace/legal-entity-lookup",
        headers=auth_headers,
        json={"inn": "7719402047"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["found"] is True
    assert body["legal_form"] == "ru_llc"
    assert body["entity_name"] == 'ООО "МОТОРИКА"'
    assert body["tax_id"] == "7719402047"
    assert body["kpp"] == "772301001"
    assert body["ogrn"] == "1157746078984"
    assert "Волгоградский" in body["legal_address"]
    assert body["state_status"] == "ACTIVE"


async def test_legal_entity_lookup_returns_not_found_for_unknown_inn(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.DADATA_API_KEY", "test-dadata-key")

    async def fake_post(payload):
        return {"suggestions": []}

    monkeypatch.setattr(dadata_module, "_post", fake_post)

    response = await test_client.post(
        "/workspace/legal-entity-lookup",
        headers=auth_headers,
        json={"inn": "0000000000"},
    )

    assert response.status_code == 200
    assert response.json()["found"] is False
    assert response.json()["entity_name"] is None


async def test_legal_entity_lookup_graceful_without_dadata_key(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.DADATA_API_KEY", "")

    response = await test_client.post(
        "/workspace/legal-entity-lookup",
        headers=auth_headers,
        json={"inn": "7719402047"},
    )

    assert response.status_code == 200
    assert response.json()["found"] is False


async def test_legal_entity_lookup_skipped_for_non_ru_workspace(
    test_client,
    auth_headers,
    test_user,
    db_session,
    monkeypatch,
):
    workspace = (await db_session.execute(select(Workspace).where(Workspace.id == test_user.workspace_id))).scalar_one()
    workspace.country_code = CountryCodeEnum.BY
    await db_session.commit()

    # Set up a key so the lookup WOULD run if the gate didn't fire.
    monkeypatch.setattr("src.config.CONFIG.DADATA_API_KEY", "test-dadata-key")

    called = {"count": 0}

    async def fake_post(payload):
        called["count"] += 1
        return {"suggestions": []}

    monkeypatch.setattr(dadata_module, "_post", fake_post)

    response = await test_client.post(
        "/workspace/legal-entity-lookup",
        headers=auth_headers,
        json={"inn": "7719402047"},
    )

    assert response.status_code == 200
    assert response.json()["found"] is False
    assert called["count"] == 0, "DaData should not be called for non-RU workspaces"


async def test_legal_entity_lookup_validates_inn_format(test_client, auth_headers):
    response = await test_client.post("/workspace/legal-entity-lookup", headers=auth_headers, json={"inn": "abc"})
    assert response.status_code == 422


async def test_legal_entity_lookup_handles_dadata_transport_error(test_client, auth_headers, monkeypatch):
    monkeypatch.setattr("src.config.CONFIG.DADATA_API_KEY", "test-dadata-key")

    async def fake_post(payload):
        raise httpx2.ConnectTimeout("dadata down")

    monkeypatch.setattr(dadata_module, "_post", fake_post)

    response = await test_client.post(
        "/workspace/legal-entity-lookup",
        headers=auth_headers,
        json={"inn": "7719402047"},
    )

    assert response.status_code == 200
    assert response.json()["found"] is False
