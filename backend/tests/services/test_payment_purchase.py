from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.enums.billing import BillingIntervalEnum, PaymentProviderEnum
from src.infrastructure.payments.base import CardProvider, CheckoutResult
from src.services.payment import PaymentService
from src.services.payment_errors import (
    BillingPlanNotFound,
    BillingPlanUnavailable,
    CheckoutProviderError,
    FreePlanPayment,
)


async def test_checkout_success(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_test_123",
        redirect_url="https://pay.example.com/tok_test_123",
        provider_payment_id="prov_pay_1",
    )
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        result = await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://app.alloya.ru/billing/success",
            fail_url="https://app.alloya.ru/billing/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )

    assert result.checkout_token == "tok_test_123"
    assert result.redirect_url == "https://pay.example.com/tok_test_123"
    assert result.payment_id is not None

    # Verify the provider was called with correct arguments.
    mock_provider.create_checkout.assert_called_once()
    call_kwargs = mock_provider.create_checkout.call_args.kwargs
    assert call_kwargs["amount"] == test_billing_plan.monthly_price
    assert call_kwargs["currency"] == test_billing_plan.currency.value
    assert call_kwargs["customer_email"] == "test@example.com"
    assert call_kwargs["notification_url"].endswith("/api/webhook/payment/cloudpayments")


async def test_checkout_plan_not_found(db_session, test_user):
    service = PaymentService(db_session)
    with pytest.raises(BillingPlanNotFound):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=uuid4(),
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_checkout_inactive_plan(db_session, test_user, create_billing_plan):
    service = PaymentService(db_session)
    inactive_plan = await create_billing_plan(slug="inactive-checkout", is_active=False)

    with pytest.raises(BillingPlanUnavailable):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=inactive_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_checkout_free_plan(db_session, test_user, create_billing_plan):
    service = PaymentService(db_session)
    free_plan = await create_billing_plan(slug="free-checkout", monthly_price=0)

    with pytest.raises(FreePlanPayment):
        await service.create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=free_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="test@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )


async def test_checkout_provider_failure(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(success=False, error="Provider unavailable")
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        with pytest.raises(CheckoutProviderError):
            await service.create_checkout(
                workspace_id=test_user.workspace_id,
                plan_id=test_billing_plan.id,
                payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
                customer_email="test@example.com",
                success_url="https://example.com/ok",
                fail_url="https://example.com/fail",
                billing_interval=BillingIntervalEnum.MONTHLY,
            )


async def test_checkout_debounce_returns_existing_widget_on_double_click(db_session, test_user, test_billing_plan):
    service = PaymentService(db_session)
    mock_result = CheckoutResult(
        success=True,
        checkout_token="tok_debounce",
        redirect_url="https://pay.example.com/tok_debounce",
        provider_payment_id="prov_debounce",
    )
    mock_provider = AsyncMock(spec=CardProvider)
    mock_provider.create_checkout = AsyncMock(return_value=mock_result)

    kwargs = {
        "workspace_id": test_user.workspace_id,
        "plan_id": test_billing_plan.id,
        "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
        "customer_email": "test@example.com",
        "success_url": "https://app.alloya.ru/ok",
        "fail_url": "https://app.alloya.ru/fail",
        "billing_interval": BillingIntervalEnum.MONTHLY,
    }

    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=mock_provider),
        patch("src.services.payment_purchase.CONFIG") as mock_config,
    ):
        mock_config.DOMAIN = "api.alloya.ru"
        first = await service.create_checkout(**kwargs)
        second = await service.create_checkout(**kwargs)

    # Second click within the debounce window must not hit the provider again.
    mock_provider.create_checkout.assert_called_once()
    assert first.payment_id == second.payment_id
    assert second.checkout_token == "tok_debounce"
    assert second.redirect_url == "https://pay.example.com/tok_debounce"
