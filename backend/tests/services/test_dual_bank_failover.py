from datetime import timedelta

from src.enums.billing import BillingIntervalEnum, LegalEntityProfileStatusEnum, PaymentChannelEnum, PaymentProviderEnum
from src.services.payment import PaymentService
from src.services.payment_reconciler import PaymentReconciler
from src.utils.time_utils import utcnow


async def test_primary_wire_provider_switch_routes_issuance_to_tochka(
    db_session,
    test_user,
    test_billing_plan,
    monkeypatch,
    patch_wire_provider,
    tochka_config,
    create_legal_entity_profile,
):
    tochka_config()
    monkeypatch.setattr(
        "src.services.payment_purchase.CONFIG.PRIMARY_WIRE_PROVIDER",
        PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    captured = patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS, {"Data": {"documentId": "doc-uuid-xyz"}, "Links": {}, "Meta": {}}
    )
    await create_legal_entity_profile()

    service = PaymentService(db_session)
    payment = await service.create_invoice_for_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        is_renewal=False,
        subscription_id=None,
    )

    assert payment.payment_provider == PaymentProviderEnum.TOCHKA_BUSINESS
    # Tochka convention: provider_transaction_id = our invoice_number (webhook join key).
    assert payment.provider_transaction_id == payment.provider_data["invoice_number"]
    assert payment.provider_data["document_id"] == "doc-uuid-xyz"
    # Single API call was made to Tochka's invoice endpoint.
    assert len(captured["requests"]) == 1
    assert "/invoice/v1.0/bills" in captured["requests"][0]["url"]


async def test_sbp_routes_through_primary_wire_provider(
    db_session,
    test_user,
    test_billing_plan,
    monkeypatch,
    patch_wire_provider,
    tochka_config,
):
    tochka_config()
    monkeypatch.setattr(
        "src.services.payment_purchase.CONFIG.PRIMARY_WIRE_PROVIDER",
        PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    captured = patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS,
        {"Data": {"qrcId": "AS-test-qr", "payload": "https://qr.nspk.ru/test"}, "Links": {}, "Meta": {}},
    )

    service = PaymentService(db_session)
    payment, deeplink = await service.create_sbp_payment_for_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
    )
    assert payment.payment_provider == PaymentProviderEnum.TOCHKA_BUSINESS
    assert payment.provider_transaction_id == "AS-test-qr"
    assert deeplink.startswith("https://qr.nspk.ru/")
    assert len(captured["requests"]) == 1
    # SBP uses the merchant + accountId compound path.
    assert (
        "/sbp/v1.0/b2b-qr-code/merchant/MF0000000001/40817810802000000008/044525104" in captured["requests"][0]["url"]
    )


async def test_debounce_is_per_rail_so_failover_reissue_is_not_suppressed(
    db_session,
    test_user,
    test_billing_plan,
    monkeypatch,
    patch_wire_provider,
    tochka_config,
    create_legal_entity_profile,
):
    tochka_config()
    profile = await create_legal_entity_profile()
    profile.status = LegalEntityProfileStatusEnum.INVOICED
    profile.invoice_number = "1234567890123"
    profile.invoiced_at = utcnow() - timedelta(minutes=10)
    profile.invoiced_via = PaymentProviderEnum.TBANK_BUSINESS
    await db_session.commit()

    monkeypatch.setattr(
        "src.services.payment_purchase.CONFIG.PRIMARY_WIRE_PROVIDER",
        PaymentProviderEnum.TOCHKA_BUSINESS,
    )
    captured = patch_wire_provider(
        PaymentProviderEnum.TOCHKA_BUSINESS, {"Data": {"documentId": "fresh-doc"}, "Links": {}, "Meta": {}}
    )

    service = PaymentService(db_session)
    payment = await service.create_invoice_for_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        is_renewal=False,
        subscription_id=None,
    )
    # Fresh Tochka issuance happened — debounce did NOT short-circuit.
    assert payment.payment_provider == PaymentProviderEnum.TOCHKA_BUSINESS
    assert payment.provider_data["document_id"] == "fresh-doc"
    assert len(captured["requests"]) == 1

    # Profile's invoiced_via is now Tochka.
    await db_session.refresh(profile)
    assert profile.invoiced_via == PaymentProviderEnum.TOCHKA_BUSINESS


async def test_debounce_holds_when_invoiced_via_matches_primary(
    db_session,
    test_user,
    test_billing_plan,
    monkeypatch,
    create_legal_entity_profile,
    create_payment,
):
    profile = await create_legal_entity_profile()
    profile.status = LegalEntityProfileStatusEnum.INVOICED
    profile.invoice_number = "1234567890123"
    profile.invoiced_at = utcnow() - timedelta(minutes=10)
    profile.invoiced_via = PaymentProviderEnum.TBANK_BUSINESS

    existing_payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        currency=test_billing_plan.currency,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        description="prior",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="tbk_existing_uuid",
        provider_data={"channel": PaymentChannelEnum.INVOICE},
    )
    await db_session.commit()

    monkeypatch.setattr(
        "src.services.payment_purchase.CONFIG.PRIMARY_WIRE_PROVIDER",
        PaymentProviderEnum.TBANK_BUSINESS,
    )

    service = PaymentService(db_session)
    returned = await service.create_invoice_for_subscription(
        workspace_id=test_user.workspace_id,
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        is_renewal=False,
        subscription_id=None,
    )
    assert returned.id == existing_payment.id


async def test_reconciler_polls_each_rail_with_its_own_client(
    db_session,
    test_user,
    test_billing_plan,
    monkeypatch,
    create_payment,
):
    monkeypatch.setattr(
        "src.services.payment_purchase.CONFIG.PRIMARY_WIRE_PROVIDER",
        PaymentProviderEnum.TOCHKA_BUSINESS,
    )

    old_payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        payment_provider=PaymentProviderEnum.TBANK_BUSINESS,
        description="pre-failover",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="tbk_stale_uuid",
    )
    # Force the created_at past the reconcile age (3 days).
    old_payment.created_at = utcnow() - timedelta(days=5)
    await db_session.commit()

    called_with = []

    class _FakeTBankProvider:
        def polls_channel(self, channel):
            return True

        async def get_sbp_status(self, qrc_id):
            return None

        async def get_invoice_status(self, invoice_id):
            called_with.append(("tbank", invoice_id))
            return None  # treated as "still pending"

    class _FakeTochkaProvider:
        def polls_channel(self, channel):
            return channel is not PaymentChannelEnum.SBP_B2B

        async def get_sbp_status(self, qrc_id):
            return None

        async def get_invoice_status(self, invoice_id):
            called_with.append(("tochka", invoice_id))
            return None

    def fake_factory(provider_enum):
        if provider_enum == PaymentProviderEnum.TBANK_BUSINESS:
            return _FakeTBankProvider()
        if provider_enum == PaymentProviderEnum.TOCHKA_BUSINESS:
            return _FakeTochkaProvider()
        raise ValueError(provider_enum)

    monkeypatch.setattr("src.services.payment_reconciler.create_wire_provider", fake_factory)

    stats = await PaymentReconciler().reconcile_wire_invoices()

    # Only the T-Bank row exists → only T-Bank provider was asked.
    assert called_with == [("tbank", "tbk_stale_uuid")]
    assert stats["checked"] == 1


async def test_reconciler_polls_tochka_by_document_id_from_provider_data(
    db_session,
    test_user,
    test_billing_plan,
    monkeypatch,
    create_payment,
):
    # provider_transaction_id = invoice_number; documentId in provider_data.
    tochka_payment = await create_payment(
        amount=test_billing_plan.monthly_price,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        description="tochka-test",
        plan_id=test_billing_plan.id,
        billing_interval=BillingIntervalEnum.MONTHLY,
        provider_transaction_id="1762800000123",
        provider_data={"invoice_number": "1762800000123", "document_id": "doc-uuid-poll-target"},
    )
    tochka_payment.created_at = utcnow() - timedelta(days=5)
    await db_session.commit()

    called_with = []

    class _FakeTochkaProvider:
        def polls_channel(self, channel):
            return channel is not PaymentChannelEnum.SBP_B2B

        async def get_sbp_status(self, qrc_id):
            return None

        async def get_invoice_status(self, invoice_id):
            called_with.append(invoice_id)
            return None

    def fake_factory(provider_enum):
        assert provider_enum == PaymentProviderEnum.TOCHKA_BUSINESS
        return _FakeTochkaProvider()

    monkeypatch.setattr("src.services.payment_reconciler.create_wire_provider", fake_factory)

    await PaymentReconciler().reconcile_wire_invoices()

    # Tochka was polled with documentId (from provider_data), NOT invoice_number.
    assert called_with == ["doc-uuid-poll-target"]
