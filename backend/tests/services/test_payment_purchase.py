import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import time_machine
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from src.enums.billing import (
    BillingIntervalEnum,
    LegalEntityProfileStatusEnum,
    LegalFormEnum,
    PaymentProviderEnum,
    PaymentStatusEnum,
    SubscriptionStatusEnum,
    TaxIdKindEnum,
)
from src.enums.common import CurrencyEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.payments.base import (
    CardProvider,
    CheckoutResult,
    InvoiceResult,
    SbpQrResult,
    WebhookEvent,
    WebhookEventType,
    WireProvider,
)
from src.middleware import setup_exception_handlers
from src.models.billing import BillingPlan, LegalEntityProfile, Payment, Subscription
from src.models.financial_archive import FinancialArchive
from src.models.workspace import Workspace
from src.services.payment import PaymentService
from src.services.payment_errors import (
    BillingPlanNotFound,
    BillingPlanUnavailable,
    CheckoutProviderError,
    FreePlanPayment,
    InvoiceProviderError,
    PaymentSetupPending,
    RenewalPaymentPending,
    SbpProviderError,
)
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY
from src.services.workspace import WorkspaceNotFound, WorkspaceService
from src.utils.time_utils import utcnow


@pytest.fixture
async def purchase_world(committed_billing_world):
    world = committed_billing_world
    async with async_session_maker() as db:
        plan = await db.get(BillingPlan, world.plan_id)
        plan.is_active = True
        subscription = await db.get(Subscription, world.subscription_id)
        subscription.status = SubscriptionStatusEnum.CANCELLED
        db.add(
            LegalEntityProfile(
                workspace_id=world.workspace_id,
                legal_form=LegalFormEnum.RU_LLC,
                entity_name="ООО Purchase",
                tax_id="7712345678",
                tax_id_kind=TaxIdKindEnum.INN_RU_ORG,
                legal_address="Москва",
                contact_email="billing@example.com",
            )
        )
        await db.commit()
    yield world
    async with async_session_maker() as db:
        await db.execute(delete(FinancialArchive).where(FinancialArchive.workspace_id == world.workspace_id))
        await db.commit()


async def _purchase_for_rail(db, world, rail):
    service = PaymentService(db)
    if rail == "card":
        result = await service.create_checkout(
            world.workspace_id,
            world.plan_id,
            PaymentProviderEnum.CLOUDPAYMENTS,
            "billing@example.com",
            "https://example.com/ok",
            "https://example.com/fail",
            BillingIntervalEnum.MONTHLY,
        )
        return result.payment_id
    if rail == "card_topup":
        result = await service.create_topup(
            world.workspace_id,
            50_000,
            PaymentProviderEnum.CLOUDPAYMENTS,
            "billing@example.com",
            "https://example.com/ok",
            "https://example.com/fail",
        )
        return result.payment_id
    if rail == "invoice":
        return (
            await service.create_invoice_for_subscription(
                world.workspace_id, world.plan_id, BillingIntervalEnum.MONTHLY, False, None
            )
        ).id
    return (
        await service.create_sbp_payment_for_subscription(
            world.workspace_id, world.plan_id, BillingIntervalEnum.MONTHLY
        )
    )[0].id


@pytest.mark.parametrize(
    "error,expected_status,message",
    [
        (WorkspaceNotFound, 404, "Рабочее пространство не найдено"),
        (PaymentSetupPending, 400, PaymentSetupPending.detail),
    ],
)
async def test_purchase_errors_use_the_shared_api_error_envelope(error, expected_status, message):
    app = FastAPI()
    setup_exception_handlers(app)

    @app.get("/purchase")
    async def purchase():
        raise error()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/purchase")
    assert response.status_code == expected_status
    assert response.json()["error"]["message"] == message


@pytest.mark.parametrize("rail", ["card", "invoice", "sbp"])
async def test_two_independent_requests_reuse_one_inflight_purchase(purchase_world, monkeypatch, rail):
    started = asyncio.Event()
    finish = asyncio.Event()

    async def bank_setup(**kwargs):
        started.set()
        await finish.wait()
        if rail == "card":
            return CheckoutResult(success=True, checkout_token="ready-widget", provider_payment_id="setup-once")
        if rail == "invoice":
            return InvoiceResult(success=True, invoice_id="invoice-once")
        return SbpQrResult(success=True, qr_id="qr-once", deeplink="https://qr.nspk.ru/once")

    provider = AsyncMock()
    provider.create_checkout.side_effect = bank_setup
    provider.create_invoice.side_effect = bank_setup
    provider.create_sbp_qr_link.side_effect = bank_setup
    monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)
    monkeypatch.setattr("src.services.payment_purchase.create_card_provider", lambda _: provider)
    monkeypatch.setattr("src.services.payment_purchase.create_wire_provider", lambda _: provider)

    async def purchase():
        async with async_session_maker() as db:
            return await _purchase_for_rail(db, purchase_world, rail)

    async with asyncio.timeout(10):
        task = asyncio.create_task(purchase())
        try:
            await started.wait()
            with pytest.raises(PaymentSetupPending):
                await purchase()
        finally:
            finish.set()
            first_id = await task
        assert await purchase() == first_id
    assert len(provider.mock_calls) == 1
    async with async_session_maker() as db:
        assert (
            await db.execute(select(Payment.id).where(Payment.workspace_id == purchase_world.workspace_id))
        ).scalars().all() == [first_id]


@pytest.mark.parametrize("rail", ["card", "card_topup", "invoice", "sbp"])
@pytest.mark.parametrize("delete_first", [False, True])
async def test_purchase_and_deletion_serialize_without_creating_post_deletion_intents(
    purchase_world,
    monkeypatch,
    rail,
    delete_first,
):
    started = asyncio.Event()
    finish = asyncio.Event()

    async def bank_setup(**kwargs):
        started.set()
        await finish.wait()
        if rail in ("card", "card_topup"):
            return CheckoutResult(success=True, checkout_token="private-token", provider_payment_id="after-delete")
        if rail == "invoice":
            return InvoiceResult(success=True, invoice_id="after-delete", pdf_url="https://example.com/private")
        return SbpQrResult(success=True, qr_id="after-delete", deeplink="https://qr.nspk.ru/private")

    provider = AsyncMock()
    provider.create_checkout.side_effect = bank_setup
    provider.create_invoice.side_effect = bank_setup
    provider.create_sbp_qr_link.side_effect = bank_setup
    monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)
    monkeypatch.setattr("src.services.payment_purchase.create_card_provider", lambda _: provider)
    monkeypatch.setattr("src.services.payment_purchase.create_wire_provider", lambda _: provider)

    async def purchase():
        async with async_session_maker() as db:
            return await _purchase_for_rail(db, purchase_world, rail)

    async def delete_workspace():
        async with async_session_maker() as db:
            await WorkspaceService(db).delete_workspace(purchase_world.workspace_id)

    async with asyncio.timeout(10):
        if delete_first:
            await delete_workspace()
            with pytest.raises(WorkspaceNotFound):
                await purchase()
            assert provider.mock_calls == []
        else:
            task = asyncio.create_task(purchase())
            try:
                await started.wait()
                await delete_workspace()
            finally:
                finish.set()
                await task
    async with async_session_maker() as db:
        assert (
            await db.execute(select(Workspace.id).where(Workspace.id == purchase_world.workspace_id))
        ).scalar_one_or_none() is None
        payments = list(
            (await db.execute(select(Payment).where(Payment.workspace_id == purchase_world.workspace_id))).scalars()
        )
        assert len(payments) == (0 if delete_first else 1)
        for payment in payments:
            assert not {"checkout_token", "redirect_url", "pdf_url", "deeplink"}.intersection(
                payment.provider_data or {}
            )


@pytest.mark.parametrize("rail", ["card", "card_topup", "invoice", "sbp"])
@pytest.mark.parametrize("change", ["delete_partner", "delete_customer", "refer_direct_customer"])
async def test_purchase_freezes_partner_attribution_before_bank_io(purchase_world, monkeypatch, rail, change):
    world = purchase_world
    async with async_session_maker() as db:
        partner = Workspace(name="Partner", slug=f"partner-{uuid4().hex}")
        db.add(partner)
        await db.flush()
        partner_id = partner.id
        workspace = await db.get(Workspace, world.workspace_id)
        original_partner_id = None if change == "refer_direct_customer" else partner_id
        workspace.partner_id = original_partner_id
        await db.commit()
    snapshots = []

    async def bank_setup(**kwargs):
        async with async_session_maker() as db:
            payment = (await db.execute(select(Payment).where(Payment.workspace_id == world.workspace_id))).scalar_one()
            snapshots.append(payment.partner_workspace_id)
            if change == "refer_direct_customer":
                workspace = await db.get(Workspace, world.workspace_id)
                workspace.partner_id = partner_id
                await db.commit()
            else:
                await WorkspaceService(db).delete_workspace(
                    partner_id if change == "delete_partner" else world.workspace_id
                )
            await PaymentService(db).process_payment_webhook(
                WebhookEvent(
                    WebhookEventType.PAYMENT_SUCCEEDED,
                    "attribution-paid",
                    payment.amount,
                    payment.currency.value,
                    {"payment_id": str(payment.id), PARTNER_ATTRIBUTION_CAPTURED_KEY: False},
                ),
                payment.payment_provider,
                skip_cross_check=True,
            )
        if rail in ("card", "card_topup"):
            return CheckoutResult(success=True, checkout_token="ready", provider_payment_id="attribution-paid")
        if rail == "invoice":
            return InvoiceResult(success=True, invoice_id="attribution-paid")
        return SbpQrResult(success=True, qr_id="attribution-paid", deeplink="https://qr.nspk.ru/attribution")

    provider = AsyncMock()
    provider.create_checkout.side_effect = bank_setup
    provider.create_invoice.side_effect = bank_setup
    provider.create_sbp_qr_link.side_effect = bank_setup
    monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)
    monkeypatch.setattr("src.services.payment_purchase.create_card_provider", lambda _: provider)
    monkeypatch.setattr("src.services.payment_purchase.create_wire_provider", lambda _: provider)
    monkeypatch.setattr("src.taskiq.tasks.notification.dispatch_notification_task.kiq", AsyncMock())
    async with asyncio.timeout(10), async_session_maker() as db:
        payment_id = await _purchase_for_rail(db, world, rail)
    assert snapshots == [original_partner_id]
    async with async_session_maker() as db:
        payment = await db.get(Payment, payment_id)
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.partner_workspace_id == original_partner_id
        assert payment.provider_data[PARTNER_ATTRIBUTION_CAPTURED_KEY] is True


@pytest.mark.parametrize("full_payment", [False, True])
async def test_legal_invoice_keeps_its_links_and_status_when_a_topup_is_paid(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    create_legal_entity_profile,
    monkeypatch,
    full_payment,
):
    await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    profile = await create_legal_entity_profile(
        status=LegalEntityProfileStatusEnum.INVOICED,
        invoice_number="tracked-invoice",
        invoiced_via=PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    tracked = await create_payment(
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="tracked-payment",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        created_at=utcnow() - timedelta(minutes=2),
        provider_data={
            "invoice_number": "tracked-invoice",
            "pdf_url": "https://bank.example/tracked.pdf",
            "incoming_invoice_url": "https://bank.example/tracked",
        },
    )
    provider = AsyncMock(spec=WireProvider)
    provider.create_invoice.return_value = InvoiceResult(
        success=True,
        invoice_id="topup-payment",
        pdf_url="https://bank.example/topup.pdf",
        incoming_invoice_url="https://bank.example/topup",
    )
    monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)
    monkeypatch.setattr("src.services.payment_purchase.create_wire_provider", lambda _: provider)
    monkeypatch.setattr("src.taskiq.tasks.notification.dispatch_notification_task.kiq", AsyncMock())
    service = PaymentService(db_session)
    topup = await service.create_invoice_for_topup(test_user.workspace_id, 50_000)
    response = await service.build_legal_entity_profile_response(profile)
    assert response.invoice_number == "tracked-invoice"
    assert response.invoice_pdf_url == "https://bank.example/tracked.pdf"
    assert response.invoice_cabinet_url == "https://bank.example/tracked"
    await service.process_payment_webhook(
        WebhookEvent(WebhookEventType.PAYMENT_SUCCEEDED, "topup-payment", topup.amount, "RUB"),
        topup.payment_provider,
        skip_cross_check=True,
    )
    await db_session.refresh(profile)
    assert profile.status == LegalEntityProfileStatusEnum.INVOICED
    assert profile.invoice_number == "tracked-invoice"
    assert tracked.status == PaymentStatusEnum.PENDING
    await service.process_payment_webhook(
        WebhookEvent(
            WebhookEventType.PAYMENT_SUCCEEDED,
            "tracked-payment",
            tracked.amount if full_payment else 100_000,
            "RUB",
        ),
        tracked.payment_provider,
        skip_cross_check=True,
    )
    await db_session.refresh(profile)
    assert profile.status == (
        LegalEntityProfileStatusEnum.PAID if full_payment else LegalEntityProfileStatusEnum.INVOICED
    )
    response = await service.build_legal_entity_profile_response(profile)
    assert response.invoice_pdf_url == "https://bank.example/tracked.pdf"
    assert response.invoice_cabinet_url == "https://bank.example/tracked"


async def test_legal_invoice_correlation_includes_the_provider(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    create_legal_entity_profile,
):
    await create_subscription(status=SubscriptionStatusEnum.CANCELLED)
    profile = await create_legal_entity_profile(
        status=LegalEntityProfileStatusEnum.INVOICED,
        invoice_number="shared-historical-number",
        invoiced_via=PaymentProviderEnum.TBANK_BUSINESS,
    )
    await create_payment(
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        created_at=utcnow() - timedelta(minutes=2),
        provider_data={"invoice_number": profile.invoice_number, "pdf_url": "https://bank.example/tracked.pdf"},
    )
    other = await create_payment(
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        provider_transaction_id="other-provider",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_data={"invoice_number": profile.invoice_number, "pdf_url": "https://bank.example/other.pdf"},
    )
    service = PaymentService(db_session)
    response = await service.build_legal_entity_profile_response(profile)
    assert response.invoice_pdf_url == "https://bank.example/tracked.pdf"
    await service.process_payment_webhook(
        WebhookEvent(WebhookEventType.PAYMENT_SUCCEEDED, "other-provider", other.amount, "RUB"),
        other.payment_provider,
        skip_cross_check=True,
    )
    await db_session.refresh(profile)
    assert other.status == PaymentStatusEnum.SUCCEEDED
    assert profile.status == LegalEntityProfileStatusEnum.INVOICED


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

    mock_provider.create_checkout.assert_called_once()
    assert first.payment_id == second.payment_id
    assert second.checkout_token == "tok_debounce"
    assert second.redirect_url == "https://pay.example.com/tok_debounce"


@pytest.mark.parametrize("different", ["interval", "amount", "currency", "renewal"])
async def test_checkout_debounce_matches_the_whole_purchase_intent(
    db_session, test_user, test_billing_plan, create_payment, different
):
    prior = await create_payment(
        plan_id=test_billing_plan.id,
        amount=test_billing_plan.monthly_price + (1 if different == "amount" else 0),
        currency=CurrencyEnum.BYN if different == "currency" else test_billing_plan.currency,
        billing_interval=BillingIntervalEnum.YEARLY if different == "interval" else BillingIntervalEnum.MONTHLY,
        subscription_id=uuid4() if different == "renewal" else None,
        provider_data={"checkout_token": "old-widget", "redirect_url": "https://pay.example/old"},
    )
    provider = AsyncMock(spec=CardProvider)
    provider.create_checkout.return_value = CheckoutResult(success=True, checkout_token="new-widget")
    with patch("src.services.payment_purchase.create_card_provider", return_value=provider):
        result = await PaymentService(db_session).create_checkout(
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            customer_email="payer@example.com",
            success_url="https://example.com/ok",
            fail_url="https://example.com/fail",
            billing_interval=BillingIntervalEnum.MONTHLY,
        )
    assert result.payment_id != prior.id
    assert result.checkout_token == "new-widget"
    provider.create_checkout.assert_awaited_once()
    payment = await db_session.get(Payment, result.payment_id)
    assert payment.amount == test_billing_plan.monthly_price
    assert payment.currency == test_billing_plan.currency
    assert payment.billing_interval == BillingIntervalEnum.MONTHLY


@pytest.mark.parametrize("rail", ["card", "invoice", "sbp"])
async def test_recovery_checkout_waits_for_an_unresolved_renewal(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    create_payment,
    rail,
):
    sub = await create_subscription(
        status=SubscriptionStatusEnum.PAST_DUE,
        current_period_end=utcnow() - timedelta(days=3),
    )
    pending = await create_payment(
        subscription_id=sub.id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        service_period_start=sub.current_period_end,
        provider_data={"unknown_outcome": True},
    )
    await db_session.commit()
    service = PaymentService(db_session)
    with (
        patch("src.services.payment_purchase.create_card_provider") as card,
        patch("src.services.payment_purchase.create_wire_provider") as wire,
        pytest.raises(RenewalPaymentPending),
    ):
        if rail == "card":
            await service.create_checkout(
                test_user.workspace_id,
                test_billing_plan.id,
                PaymentProviderEnum.CLOUDPAYMENTS,
                "payer@example.com",
                "https://example.com/ok",
                "https://example.com/fail",
                BillingIntervalEnum.MONTHLY,
            )
        elif rail == "invoice":
            await service.create_invoice_for_subscription(
                test_user.workspace_id,
                test_billing_plan.id,
                BillingIntervalEnum.MONTHLY,
                False,
                None,
            )
        else:
            await service.create_sbp_payment_for_subscription(
                test_user.workspace_id,
                test_billing_plan.id,
                BillingIntervalEnum.MONTHLY,
            )
    card.assert_not_called()
    wire.assert_not_called()
    assert (
        await db_session.execute(select(Payment.id).where(Payment.workspace_id == test_user.workspace_id))
    ).scalars().all() == [pending.id]


@pytest.mark.parametrize("topup", [False, True])
@pytest.mark.parametrize("setup_success", [False, True])
async def test_card_setup_return_cannot_overwrite_a_settled_callback(
    db_session,
    test_user,
    test_billing_plan,
    create_subscription,
    topup,
    setup_success,
):
    if topup:
        await create_subscription(credit_balance=0)
    service = PaymentService(db_session)

    async def settle_before_return(**kwargs):
        await service.process_payment_webhook(
            WebhookEvent(
                event_type=WebhookEventType.PAYMENT_SUCCEEDED,
                provider_transaction_id="actual-transaction",
                amount=kwargs["amount"],
                currency=kwargs["currency"],
                metadata={"payment_id": kwargs["order_id"]},
            ),
            PaymentProviderEnum.CLOUDPAYMENTS,
            skip_cross_check=True,
        )
        return CheckoutResult(
            success=setup_success,
            checkout_token="stale-widget",
            redirect_url="https://pay.example/stale",
            provider_payment_id="setup-id",
            error="stale refusal",
        )

    provider = AsyncMock(spec=CardProvider)
    provider.create_checkout.side_effect = settle_before_return
    with (
        patch("src.services.payment_purchase.create_card_provider", return_value=provider),
        patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock),
    ):
        common = {
            "workspace_id": test_user.workspace_id,
            "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
            "customer_email": "payer@example.com",
            "success_url": "https://example.com/ok",
            "fail_url": "https://example.com/fail",
        }
        if topup:
            response = await service.create_topup(**common, amount=50_000)
        else:
            response = await service.create_checkout(
                **common,
                plan_id=test_billing_plan.id,
                billing_interval=BillingIntervalEnum.MONTHLY,
            )
    payment = await db_session.get(Payment, response.payment_id)
    assert payment.status == PaymentStatusEnum.SUCCEEDED
    assert payment.received_amount == payment.amount
    assert payment.provider_transaction_id == "actual-transaction"
    assert not (payment.provider_data or {}).get("error")
    assert not (payment.provider_data or {}).get("checkout_token")
    assert response.checkout_token is None
    if topup:
        sub = (
            await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
        ).scalar_one()
        assert sub.credit_balance == 50_000


@pytest.mark.parametrize("setup_success", [False, True])
async def test_checkout_setup_after_workspace_deletion_keeps_the_archive_minimized(
    db_session,
    test_user,
    test_billing_plan,
    setup_success,
):
    workspace_id = test_user.workspace_id
    payment_ids = []

    async def delete_before_return(**kwargs):
        payment_ids.append(UUID(kwargs["order_id"]))
        await WorkspaceService(db_session).delete_workspace(workspace_id)
        archive = (
            await db_session.execute(select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
        ).scalar_one()
        archive.obligations_resolved_at = utcnow()
        archive.resolution_reference = "prior-review"
        await db_session.commit()
        return CheckoutResult(
            success=setup_success,
            checkout_token="private-token",
            redirect_url="https://pay.example/private",
            provider_payment_id="late-setup-id",
            error="payer@example.com refused",
        )

    provider = AsyncMock(spec=CardProvider)
    provider.create_checkout.side_effect = delete_before_return
    with patch("src.services.payment_purchase.create_card_provider", return_value=provider):
        args = {
            "workspace_id": workspace_id,
            "plan_id": test_billing_plan.id,
            "payment_provider": PaymentProviderEnum.CLOUDPAYMENTS,
            "customer_email": "payer@example.com",
            "success_url": "https://example.com/ok",
            "fail_url": "https://example.com/fail",
            "billing_interval": BillingIntervalEnum.MONTHLY,
        }
        if setup_success:
            await PaymentService(db_session).create_checkout(**args)
        else:
            with pytest.raises(CheckoutProviderError):
                await PaymentService(db_session).create_checkout(**args)
    assert (
        await db_session.execute(select(Workspace.id).where(Workspace.id == workspace_id))
    ).scalar_one_or_none() is None
    payment = await db_session.get(Payment, payment_ids[0])
    assert payment.provider_data == {
        PARTNER_ATTRIBUTION_CAPTURED_KEY: True,
        **({} if setup_success else {"error": "provider_error"}),
    }
    archive = (
        await db_session.execute(select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
    ).scalar_one()
    assert archive.obligations_resolved_at is None
    assert archive.resolution_reference is None


@pytest.mark.parametrize("rail", ["invoice", "sbp"])
@pytest.mark.parametrize("setup_success", [False, True])
@pytest.mark.parametrize("archive_before_return", [False, True])
async def test_wire_setup_return_respects_settlement_and_financial_retention(
    db_session,
    test_user,
    test_billing_plan,
    create_legal_entity_profile,
    monkeypatch,
    rail,
    setup_success,
    archive_before_return,
):
    workspace_id = test_user.workspace_id
    await create_legal_entity_profile()
    monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)
    service = PaymentService(db_session)
    payment_ids = []

    async def return_after_external_change(**kwargs):
        payment = (await db_session.execute(select(Payment).where(Payment.workspace_id == workspace_id))).scalar_one()
        payment_ids.append(payment.id)
        if archive_before_return:
            await WorkspaceService(db_session).delete_workspace(workspace_id)
            archive = (
                await db_session.execute(select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
            ).scalar_one()
            archive.obligations_resolved_at = utcnow()
            archive.resolution_reference = "earlier-review"
            await db_session.commit()
        else:
            await service.process_payment_webhook(
                WebhookEvent(
                    WebhookEventType.PAYMENT_SUCCEEDED,
                    "wire-paid-before-return",
                    payment.amount,
                    payment.currency.value,
                    (
                        {"invoice_number": kwargs["invoice_number"]}
                        if rail == "invoice"
                        else {"payment_id": str(payment.id)}
                    ),
                ),
                PaymentProviderEnum.TOCHKA_BUSINESS,
                skip_cross_check=True,
            )
        if rail == "invoice":
            return InvoiceResult(
                success=setup_success,
                invoice_id="setup-invoice",
                pdf_url="https://pay.example/private.pdf",
                incoming_invoice_url="https://pay.example/private-invoice",
                metadata={"token": "private-token", "payer_email": "payer@example.com"},
                error="payer@example.com refused",
            )
        return SbpQrResult(
            success=setup_success,
            qr_id="setup-qr",
            deeplink="https://qr.nspk.ru/private",
            error="payer@example.com refused",
        )

    provider = AsyncMock(spec=WireProvider)
    provider.create_invoice.side_effect = return_after_external_change
    provider.create_sbp_qr_link.side_effect = return_after_external_change

    async def create_purchase():
        if rail == "invoice":
            return await service.create_invoice_for_subscription(
                workspace_id,
                test_billing_plan.id,
                BillingIntervalEnum.MONTHLY,
                False,
                None,
            )
        return await service.create_sbp_payment_for_subscription(
            workspace_id,
            test_billing_plan.id,
            BillingIntervalEnum.MONTHLY,
        )

    with (
        patch("src.services.payment_purchase.create_wire_provider", return_value=provider),
        patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock),
    ):
        if archive_before_return and not setup_success:
            with pytest.raises(InvoiceProviderError if rail == "invoice" else SbpProviderError):
                await create_purchase()
        else:
            await create_purchase()
    payment = await db_session.get(Payment, payment_ids[0])
    if archive_before_return:
        assert (
            await db_session.execute(select(Workspace.id).where(Workspace.id == workspace_id))
        ).scalar_one_or_none() is None
        assert not {"token", "payer_email", "pdf_url", "incoming_invoice_url", "deeplink"}.intersection(
            payment.provider_data
        )
        if not setup_success:
            assert payment.provider_data["error"] == "provider_error"
        archive = (
            await db_session.execute(select(FinancialArchive).where(FinancialArchive.workspace_id == workspace_id))
        ).scalar_one()
        assert archive.obligations_resolved_at is None
        assert archive.resolution_reference is None
    else:
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.received_amount == payment.amount
        assert payment.provider_transaction_id == "wire-paid-before-return"
        assert not {"token", "payer_email", "pdf_url", "incoming_invoice_url", "deeplink", "error"}.intersection(
            payment.provider_data or {}
        )
        if rail == "invoice":
            profile = (
                await db_session.execute(
                    select(LegalEntityProfile).where(LegalEntityProfile.workspace_id == workspace_id)
                )
            ).scalar_one()
            assert profile.status == LegalEntityProfileStatusEnum.PAID
            assert profile.invoice_number == payment.provider_data["invoice_number"]
            assert profile.invoiced_via == payment.payment_provider


@pytest.mark.parametrize("rail", ["invoice", "sbp"])
async def test_simultaneous_workspace_purchases_have_unique_committed_bank_references(
    committed_billing_world,
    monkeypatch,
    rail,
):
    first_id = committed_billing_world.workspace_id
    second_id = uuid4()
    async with async_session_maker() as db:
        first = await db.get(Subscription, committed_billing_world.subscription_id)
        db.add(Workspace(id=second_id, name="Concurrent order", slug=f"orders-{second_id.hex}"))
        await db.flush()
        db.add(
            Subscription(
                workspace_id=second_id,
                plan_id=committed_billing_world.plan_id,
                status=SubscriptionStatusEnum.ACTIVE,
                current_period_start=first.current_period_start,
                current_period_end=first.current_period_end,
                usage_cycle_start=first.usage_cycle_start,
            )
        )
        for workspace_id in (first_id, second_id):
            db.add(
                LegalEntityProfile(
                    workspace_id=workspace_id,
                    legal_form=LegalFormEnum.RU_LLC,
                    entity_name="ООО Concurrent",
                    tax_id="7712345678",
                    tax_id_kind=TaxIdKindEnum.INN_RU_ORG,
                    legal_address="Москва",
                    contact_email="billing@example.com",
                )
            )
        await db.commit()

    barrier = asyncio.Barrier(2)
    observed = []

    async def bank_return(**kwargs):
        await barrier.wait()
        async with async_session_maker() as db:
            payments = list(
                (await db.execute(select(Payment).where(Payment.workspace_id.in_([first_id, second_id])))).scalars()
            )
            assert len(payments) == 2
            key = "invoice_number" if rail == "invoice" else "order_ref"
            references = {payment.provider_data[key] for payment in payments}
            assert len(references) == 2
            assert all(reference.isdigit() and len(reference) == 13 for reference in references)
            assert all(payment.provider_transaction_id is None for payment in payments)
            reference = (
                kwargs["invoice_number"]
                if rail == "invoice"
                else next(ref for ref in references if ref in kwargs["purpose"])
            )
            observed.append(reference)
        await barrier.wait()
        if rail == "invoice":
            return InvoiceResult(success=True, invoice_id=f"bank-{reference}")
        return SbpQrResult(success=True, qr_id=f"qr-{reference}", deeplink=f"https://qr.nspk.ru/{reference}")

    provider = AsyncMock(spec=WireProvider)
    provider.create_invoice.side_effect = bank_return
    provider.create_sbp_qr_link.side_effect = bank_return
    monkeypatch.setattr("src.config.CONFIG.PRIMARY_WIRE_PROVIDER", PaymentProviderEnum.TOCHKA_BUSINESS)
    monkeypatch.setattr("src.services.payment_purchase.create_wire_provider", lambda _: provider)

    async def purchase(workspace_id):
        async with async_session_maker() as db:
            service = PaymentService(db)
            if rail == "invoice":
                return await service.create_invoice_for_topup(workspace_id, 50_000)
            return (await service.create_sbp_payment_for_topup(workspace_id, 50_000))[0]

    try:
        with time_machine.travel("2027-07-20T12:00:00Z", tick=False):
            async with asyncio.timeout(10):
                payments = await asyncio.gather(purchase(first_id), purchase(second_id))
        assert len(set(observed)) == 2
        assert {payment.workspace_id for payment in payments} == {first_id, second_id}
    finally:
        async with async_session_maker() as db:
            await db.execute(delete(Payment).where(Payment.workspace_id == second_id))
            await db.execute(delete(Workspace).where(Workspace.id == second_id))
            await db.commit()
