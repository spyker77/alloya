from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete

from src.enums.billing import InvoiceStatusEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum, WorkspaceRoleEnum
from src.infrastructure.payments.base import CheckoutResult
from src.models.billing import Invoice, Subscription
from src.utils.time_utils import utcnow


async def test_list_plans_returns_active(test_client, create_billing_plan, auth_headers):
    plan = await create_billing_plan()
    response = await test_client.get("/billing/plans", headers=auth_headers)
    assert response.status_code == 200
    plans = response.json()
    assert len(plans) >= 1
    assert any(p["slug"] == plan.slug for p in plans)


async def test_list_plans_excludes_inactive(test_client, db_session, auth_headers, create_billing_plan):
    inactive = await create_billing_plan(
        name="Hidden",
        slug=f"hidden-{uuid4().hex[:8]}",
        tier="oasis",
        monthly_price=9_900_000,
        is_active=False,
    )

    response = await test_client.get("/billing/plans", headers=auth_headers)
    assert response.status_code == 200
    slugs = [p["slug"] for p in response.json()]
    assert inactive.slug not in slugs


async def test_get_subscription_active(test_client, auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.get("/billing/subscription", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "active"
    assert data["plan"]["tier"] == "sprout"


async def test_get_subscription_fresh_signup_returns_trial(test_client, auth_headers):
    response = await test_client.get("/billing/subscription", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data is not None
    assert data["status"] == "trialing"
    assert data["plan"]["slug"] == "trial"


async def test_get_subscription_none_when_row_deleted(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.get("/billing/subscription", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() is None


async def test_cancel_at_period_end(test_client, auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.post("/billing/cancel", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["cancel_at_period_end"] is True
    # Status stays ACTIVE until the renewal cron flips it at current_period_end.
    assert data["status"] == "active"


async def test_cancel_no_subscription(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.post("/billing/cancel", headers=auth_headers)
    assert response.status_code == 404


async def test_cancel_trialing_subscription_flips_cancel_at_period_end(test_client, auth_headers):
    response = await test_client.post("/billing/cancel", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["cancel_at_period_end"] is True


async def test_cancel_requires_owner(test_client, create_auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post("/billing/cancel", headers=member_headers)
    assert response.status_code == 403


async def test_list_payments(test_client, auth_headers, create_payment):
    await create_payment(
        amount=2_990_000,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="txn-api-test-1",
        description="Tree plan",
        paid_at=utcnow(),
    )
    response = await test_client.get("/billing/payments", headers=auth_headers)
    assert response.status_code == 200
    payments = response.json()
    assert len(payments) >= 1
    assert payments[0]["provider_transaction_id"] == "txn-api-test-1"


async def test_list_payments_empty(test_client, auth_headers):
    response = await test_client.get("/billing/payments", headers=auth_headers)
    assert response.status_code == 200
    assert response.json() == []


async def test_list_payment_methods(test_client, auth_headers, create_payment_method):
    await create_payment_method()
    response = await test_client.get("/billing/payment-methods", headers=auth_headers)
    assert response.status_code == 200
    methods = response.json()
    assert len(methods) >= 1
    assert methods[0]["card_last_four"] == "4242"
    # Token should NOT be exposed in the API response — neither the old
    # plaintext field nor the new encrypted-at-rest columns.
    assert "provider_token" not in methods[0]
    assert "provider_token_encrypted" not in methods[0]
    assert "encryption_key_version" not in methods[0]


async def test_delete_payment_method(test_client, auth_headers, create_payment_method):
    method = await create_payment_method()
    response = await test_client.delete(f"/billing/payment-methods/{method.id}", headers=auth_headers)
    assert response.status_code == 204


async def test_delete_payment_method_not_found(test_client, auth_headers):
    response = await test_client.delete(f"/billing/payment-methods/{uuid4()}", headers=auth_headers)
    assert response.status_code == 404


async def test_overview_with_data(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    create_payment,
    create_payment_method,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    await create_payment(
        amount=2_990_000,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_transaction_id="txn-api-test-1",
        description="Tree plan",
        paid_at=utcnow(),
    )
    await create_payment_method()

    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()

    assert data["subscription"] is not None
    assert data["subscription"]["status"] == "active"
    assert len(data["payment_methods"]) >= 1
    assert len(data["recent_payments"]) >= 1


async def test_overview_fresh_signup_returns_trial(test_client, auth_headers):
    response = await test_client.get("/billing/overview", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()

    assert data["subscription"] is not None
    assert data["subscription"]["status"] == "trialing"
    assert data["trial"] is not None
    assert data["trial"]["plan_name"] == "Trial"
    assert data["trial"]["at_cap"] is False
    assert data["trial"]["used_minutes"] == 0
    assert data["trial"]["remaining_minutes"] == data["trial"]["included_minutes"]
    assert data["payment_methods"] == []
    assert data["recent_payments"] == []


async def test_overview_requires_owner(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.get("/billing/overview", headers=member_headers)
    assert response.status_code == 403


async def test_subscribe_success(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()

    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_subscribe_test",
        redirect_url="https://pay.example.com/tok_subscribe_test",
        provider_payment_id="prov_sub_1",
    )
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        patch("src.services.payment.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        response = await test_client.post(
            "/billing/subscribe",
            json={
                "plan_id": str(plan.id),
                "payment_provider": "cloudpayments",
                "success_url": "https://app.alloya.ru/billing/success",
                "fail_url": "https://app.alloya.ru/billing/fail",
            },
            headers=auth_headers,
        )

    assert response.status_code == 201
    data = response.json()
    assert data["checkout_token"] == "tok_subscribe_test"
    assert data["redirect_url"] == "https://pay.example.com/tok_subscribe_test"
    assert data["payment_id"] is not None


async def test_subscribe_requires_owner(test_client, create_auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(plan.id),
            "payment_provider": "cloudpayments",
            "success_url": "https://example.com/ok",
            "fail_url": "https://example.com/fail",
        },
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_subscribe_plan_not_found(test_client, auth_headers):
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(uuid4()),
            "payment_provider": "cloudpayments",
            "success_url": "https://example.com/ok",
            "fail_url": "https://example.com/fail",
        },
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_subscribe_rejects_http_url(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(plan.id),
            "payment_provider": "cloudpayments",
            "success_url": "http://example.com/ok",
            "fail_url": "https://example.com/fail",
        },
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_subscribe_rejects_javascript_url(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    response = await test_client.post(
        "/billing/subscribe",
        json={
            "plan_id": str(plan.id),
            "payment_provider": "cloudpayments",
            "success_url": "javascript:alert(1)",
            "fail_url": "https://example.com/fail",
        },
        headers=auth_headers,
    )
    assert response.status_code == 422


async def test_delete_blocked_with_active_subscription(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    method = await create_payment_method()

    response = await test_client.delete(f"/billing/payment-methods/{method.id}", headers=auth_headers)
    assert response.status_code == 409
    assert "Нельзя удалить" in response.text


async def test_set_default_payment_method_promotes(test_client, auth_headers, create_payment_method):
    await create_payment_method(card_last_four="1111")
    target = await create_payment_method(card_last_four="2222", is_default=False)

    response = await test_client.patch(f"/billing/payment-methods/{target.id}/set-default", headers=auth_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(target.id)
    assert data["is_default"] is True


async def test_set_default_payment_method_404_on_missing(test_client, auth_headers):
    response = await test_client.patch(f"/billing/payment-methods/{uuid4()}/set-default", headers=auth_headers)
    assert response.status_code == 404


async def test_set_default_payment_method_requires_owner(test_client, create_auth_headers, create_payment_method):
    method = await create_payment_method(is_default=False)
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)

    response = await test_client.patch(f"/billing/payment-methods/{method.id}/set-default", headers=member_headers)
    assert response.status_code == 403


async def test_set_default_payment_method_404_for_other_workspace(
    test_client,
    auth_headers,
    create_payment_method,
    create_test_user,
):
    other_user = await create_test_user()
    method = await create_payment_method(owner=other_user, is_default=False)

    response = await test_client.patch(f"/billing/payment-methods/{method.id}/set-default", headers=auth_headers)
    assert response.status_code == 404


async def test_topup_success(test_client, auth_headers):
    mock_provider = AsyncMock()
    mock_provider.create_checkout = AsyncMock(
        return_value=CheckoutResult(
            success=True,
            checkout_token="tok_topup",
            redirect_url="https://pay.example.com/tok_topup",
            provider_payment_id="prov_topup_1",
        )
    )
    with (
        patch("src.services.payment.create_payment_provider", return_value=mock_provider),
        patch("src.services.payment.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        response = await test_client.post(
            "/billing/topup",
            json={
                "amount": 100_000,
                "payment_provider": "cloudpayments",
                "success_url": "https://app.alloya.ru/topup/ok",
                "fail_url": "https://app.alloya.ru/topup/fail",
            },
            headers=auth_headers,
        )

    assert response.status_code == 201
    body = response.json()
    assert body["checkout_token"] == "tok_topup"


@pytest.mark.parametrize(
    "field,value,expected_status",
    [
        ("amount", 5_000, 422),  # below 10_000 kopecks min
        ("success_url", "http://example.com/ok", 422),  # http not allowed
        ("fail_url", "javascript:alert(1)", 422),
    ],
    ids=["amount-too-low", "http-success-url", "javascript-fail-url"],
)
async def test_topup_validation_rejects_bad_inputs(test_client, auth_headers, field, value, expected_status):
    payload = {
        "amount": 100_000,
        "payment_provider": "cloudpayments",
        "success_url": "https://app.alloya.ru/topup/ok",
        "fail_url": "https://app.alloya.ru/topup/fail",
    }
    payload[field] = value
    response = await test_client.post("/billing/topup", json=payload, headers=auth_headers)
    assert response.status_code == expected_status


async def test_topup_requires_owner(test_client, create_auth_headers):
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/topup",
        json={
            "amount": 100_000,
            "payment_provider": "cloudpayments",
            "success_url": "https://app.alloya.ru/topup/ok",
            "fail_url": "https://app.alloya.ru/topup/fail",
        },
        headers=member_headers,
    )
    assert response.status_code == 403


async def test_set_auto_reload_enables_with_valid_thresholds(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    await create_payment_method()

    response = await test_client.put(
        "/billing/auto-reload",
        json={"enabled": True, "threshold_minor": 50_000, "amount_minor": 100_000},
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["auto_reload_enabled"] is True
    assert body["auto_reload_threshold_minor"] == 50_000
    assert body["auto_reload_amount_minor"] == 100_000


async def test_set_auto_reload_disables_clears_thresholds(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    create_payment_method,
):
    plan = await create_billing_plan()
    await create_subscription(
        plan=plan,
        auto_reload_enabled=True,
        auto_reload_threshold_minor=1,
        auto_reload_amount_minor=10_000,
    )
    await create_payment_method()

    response = await test_client.put(
        "/billing/auto-reload",
        json={"enabled": False, "threshold_minor": None, "amount_minor": None},
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["auto_reload_enabled"] is False
    assert body["auto_reload_threshold_minor"] is None
    assert body["auto_reload_amount_minor"] is None


@pytest.mark.parametrize(
    "payload,reason",
    [
        ({"enabled": True, "threshold_minor": None, "amount_minor": None}, "missing-thresholds"),
        ({"enabled": True, "threshold_minor": 50_000, "amount_minor": 5_000}, "amount-below-min"),
    ],
)
async def test_set_auto_reload_rejects_invalid_combinations(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
    payload,
    reason,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.put("/billing/auto-reload", json=payload, headers=auth_headers)
    assert response.status_code == 400


async def test_set_auto_reload_404_when_no_subscription(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.put(
        "/billing/auto-reload",
        json={"enabled": False, "threshold_minor": None, "amount_minor": None},
        headers=auth_headers,
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "spend_cap",
    [0, 100_000, None],
    ids=["zero", "positive", "null-removes-cap"],
)
async def test_set_spend_cap_persists(test_client, auth_headers, create_billing_plan, create_subscription, spend_cap):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.put("/billing/spend-cap", json={"spend_cap": spend_cap}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json()["spend_cap"] == spend_cap


async def test_set_spend_cap_404_when_no_subscription(test_client, auth_headers, test_user, db_session):
    await db_session.execute(delete(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    await db_session.commit()
    response = await test_client.put("/billing/spend-cap", json={"spend_cap": 50_000}, headers=auth_headers)
    assert response.status_code == 404


async def test_set_spend_cap_rejects_negative(test_client, auth_headers, create_billing_plan, create_subscription):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.put("/billing/spend-cap", json={"spend_cap": -1}, headers=auth_headers)
    assert response.status_code == 422


async def test_change_plan_400_when_no_active_subscription(test_client, auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(plan.id), "billing_interval": "monthly"},
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_change_plan_400_when_target_plan_missing(
    test_client,
    auth_headers,
    create_billing_plan,
    create_subscription,
):
    plan = await create_billing_plan()
    await create_subscription(plan=plan)
    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(uuid4()), "billing_interval": "monthly"},
        headers=auth_headers,
    )
    assert response.status_code == 400


async def test_change_plan_requires_owner(test_client, create_auth_headers, create_billing_plan):
    plan = await create_billing_plan()
    member_headers = await create_auth_headers(workspace_role=WorkspaceRoleEnum.MEMBER)
    response = await test_client.post(
        "/billing/change-plan",
        json={"new_plan_id": str(plan.id), "billing_interval": "monthly"},
        headers=member_headers,
    )
    assert response.status_code == 403


async def _create_invoice(
    db_session,
    workspace_id,
    status: InvoiceStatusEnum = InvoiceStatusEnum.FINALIZED,
    **overrides,
):
    now = utcnow()
    invoice = Invoice(
        number=overrides.pop("number", f"INV-{uuid4().hex[:8]}"),
        period_start=overrides.pop("period_start", now),
        period_end=overrides.pop("period_end", now),
        line_items=overrides.pop("line_items", []),
        subtotal=overrides.pop("subtotal", 9_900),
        credit_applied=overrides.pop("credit_applied", 0),
        total=overrides.pop("total", 9_900),
        currency=overrides.pop("currency", CurrencyEnum.RUB),
        status=status,
        issued_at=overrides.pop("issued_at", now),
        workspace_id=workspace_id,
        **overrides,
    )
    db_session.add(invoice)
    await db_session.commit()
    await db_session.refresh(invoice)
    return invoice


async def test_list_invoices_returns_only_workspace_rows(
    test_client,
    auth_headers,
    db_session,
    test_user,
    create_test_user,
):
    await _create_invoice(db_session, test_user.workspace_id, number="INV-OURS")
    other_user = await create_test_user()
    await _create_invoice(db_session, other_user.workspace_id, number="INV-OTHER")

    response = await test_client.get("/billing/invoices", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    numbers = {inv["number"] for inv in body}
    assert "INV-OURS" in numbers
    assert "INV-OTHER" not in numbers


@pytest.mark.parametrize(
    "limit,offset,expected_count",
    [
        (50, 0, 3),
        (2, 0, 2),
        (50, 2, 1),
    ],
    ids=["all", "limit-2", "offset-2"],
)
async def test_list_invoices_pagination(
    test_client,
    auth_headers,
    db_session,
    test_user,
    limit,
    offset,
    expected_count,
):
    for i in range(3):
        await _create_invoice(db_session, test_user.workspace_id, number=f"INV-{i}")
    response = await test_client.get(f"/billing/invoices?limit={limit}&offset={offset}", headers=auth_headers)
    assert response.status_code == 200
    assert len(response.json()) == expected_count


async def test_get_invoice_returns_full_record(test_client, auth_headers, db_session, test_user):
    invoice = await _create_invoice(db_session, test_user.workspace_id, total=12_345)
    response = await test_client.get(f"/billing/invoices/{invoice.id}", headers=auth_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(invoice.id)
    assert body["total"] == 12_345


async def test_get_invoice_404_for_other_workspace(test_client, auth_headers, db_session, create_test_user):
    other_user = await create_test_user()
    invoice = await _create_invoice(db_session, other_user.workspace_id)
    response = await test_client.get(f"/billing/invoices/{invoice.id}", headers=auth_headers)
    assert response.status_code == 404


async def test_get_invoice_404_for_missing_id(test_client, auth_headers):
    response = await test_client.get(f"/billing/invoices/{uuid4()}", headers=auth_headers)
    assert response.status_code == 404
