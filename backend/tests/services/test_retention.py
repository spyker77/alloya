from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.config import CONFIG
from src.enums.billing import BalanceReasonEnum, InvoiceStatusEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import CountryCodeEnum, CurrencyEnum
from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Invoice, LegalEntityProfile, Payment, PaymentReceipt, PaymentRefund, Subscription
from src.models.call import Call
from src.models.financial_archive import FinancialArchive
from src.models.partner import PartnerCommissionAllocation, PartnerStatement
from src.models.usage_cycle import SubscriptionUsageCycle
from src.models.user import User
from src.models.workspace import Workspace
from src.services.demo import DEMO_WORKSPACE_SLUG
from src.services.financial_retention import (
    FinancialObligationsUnresolved,
    FinancialRetentionService,
    financial_retention_deadline,
    refresh_archive_obligations,
    resolve_archive_obligations,
)
from src.services.ledger import apply_balance_delta
from src.services.partner import PartnerService
from src.services.partner_tier import add_months, month_start
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY, retain_financial_metadata
from src.services.retention import RetentionService
from src.services.user import UserService
from src.services.workspace import WorkspaceService
from src.utils.time_utils import utcnow


async def _age_call(db_session, call_id, days):
    await db_session.execute(update(Call).where(Call.id == call_id).values(created_at=utcnow() - timedelta(days=days)))
    await db_session.commit()


async def _mark_demo_workspace(db_session, workspace_id):
    await db_session.execute(update(Workspace).where(Workspace.id == workspace_id).values(slug=DEMO_WORKSPACE_SLUG))
    await db_session.commit()


async def test_purge_expired_calls_deletes_old_keeps_recent(db_session, create_call, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    old = await create_call(with_recording=True)
    recent = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=400)

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 1
    mock_delete_file.assert_awaited_once_with(old.recording_key)
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Call).where(Call.id == recent.id))).scalar_one_or_none() is not None


async def test_purge_expired_calls_keeps_retry_handle_when_recording_delete_fails(
    db_session,
    create_call,
    monkeypatch,
):
    mock_delete_file = AsyncMock(side_effect=Exception("storage unavailable"))
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    old = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=400)

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 0
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is not None


async def test_purge_expired_calls_noop_when_none_expired(db_session, create_call, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    await create_call(with_recording=True)
    await db_session.commit()

    purged = await RetentionService(db_session).purge_expired_calls(retention_days=365)

    assert purged == 0
    mock_delete_file.assert_not_awaited()


async def test_expired_demo_calls_are_destroyed_with_recordings(db_session, create_call, test_user, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    await _mark_demo_workspace(db_session, test_user.workspace_id)
    old = await create_call(with_recording=True)
    fresh = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old.id, days=31)

    purged = await RetentionService(db_session).purge_demo_calls()

    assert purged == 1
    mock_delete_file.assert_awaited_once_with(old.recording_key)
    assert (await db_session.execute(select(Call).where(Call.id == old.id))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Call).where(Call.id == fresh.id))).scalar_one_or_none() is not None


async def test_demo_purge_never_touches_customer_workspaces(
    db_session,
    create_call,
    create_test_user,
    test_user,
    monkeypatch,
):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    await _mark_demo_workspace(db_session, test_user.workspace_id)
    customer = await create_test_user()
    old_customer_call = await create_call(owner=customer, with_recording=True)
    await db_session.commit()
    await _age_call(db_session, old_customer_call.id, days=40)

    purged = await RetentionService(db_session).purge_demo_calls()

    assert purged == 0
    mock_delete_file.assert_not_awaited()
    call = (await db_session.execute(select(Call).where(Call.id == old_customer_call.id))).scalar_one_or_none()
    assert call is not None


async def test_demo_purge_is_a_noop_before_the_demo_workspace_exists(db_session, create_call, monkeypatch):
    mock_delete_file = AsyncMock()
    monkeypatch.setattr("src.services.retention.delete_file", mock_delete_file)
    aged = await create_call(with_recording=True)
    await db_session.commit()
    await _age_call(db_session, aged.id, days=40)

    assert await RetentionService(db_session).purge_demo_calls() == 0
    mock_delete_file.assert_not_awaited()


@pytest.mark.parametrize("entrypoint", ["workspace", "account"])
async def test_operational_erasure_retains_only_financial_identity_and_obligations(
    db_session,
    test_user,
    create_subscription,
    create_payment,
    create_legal_entity_profile,
    create_call,
    entrypoint,
):
    subscription = await create_subscription(credit_balance=12_345)
    payment = await create_payment(
        subscription_id=subscription.id,
        status=PaymentStatusEnum.SUCCEEDED,
        provider_data={
            "document_id": "bank-document",
            "credit_applied": 500,
            "Token": "secret-card-token",
            "Email": "private@example.com",
            "checkout_token": "secret-checkout",
            "purpose": "Оплата от Иванова Ивана",
            "redirect_url": "https://bank.example/secret",
        },
    )
    profile = await create_legal_entity_profile(contact_name="Не сохранять", contact_phone="+79990000111")
    call = await create_call()
    now = utcnow()
    ledger = BalanceEntry(
        workspace_id=test_user.workspace_id,
        subscription_id=subscription.id,
        delta_minor=12_345,
        balance_after=12_345,
        reason=BalanceReasonEnum.TOPUP,
        currency=CurrencyEnum.RUB,
    )
    invoice = Invoice(
        number=f"archive-{uuid4().hex[:20]}",
        workspace_id=test_user.workspace_id,
        subscription_id=subscription.id,
        payment_id=payment.id,
        period_start=now,
        period_end=now + timedelta(days=30),
        status=InvoiceStatusEnum.FINALIZED,
    )
    refund = PaymentRefund(payment_id=payment.id, amount_minor=1_000)
    cycle = SubscriptionUsageCycle(
        subscription_id=subscription.id,
        starts_at=now,
        bundle_seconds_used=60,
        bundle_adjustment_seconds=0,
        debit_minor=0,
    )
    db_session.add_all([ledger, invoice, refund, cycle])
    await db_session.commit()

    if entrypoint == "workspace":
        assert await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    else:
        assert (await UserService(db_session).delete_user(test_user.user.id)).workspace_deleted

    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    assert archive.wallet_balance_minor == 12_345
    assert archive.service_paid_until == subscription.current_period_end
    assert archive.obligations_resolved_at is None
    assert archive.contact_email == profile.contact_email
    assert archive.legal_name == profile.entity_name
    assert archive.tax_id == profile.tax_id
    assert archive.retain_until == financial_retention_deadline(archive.closed_at, CountryCodeEnum.RU)
    assert (await db_session.execute(select(Payment.provider_data).where(Payment.id == payment.id))).scalar_one() == {
        "document_id": "bank-document",
        "credit_applied": 500,
    }
    for model, record in [
        (Payment, payment),
        (Invoice, invoice),
        (PaymentRefund, refund),
        (BalanceEntry, ledger),
        (SubscriptionUsageCycle, cycle),
    ]:
        assert (await db_session.execute(select(model.id).where(model.id == record.id))).scalar_one() == record.id
    for model, record_id in [
        (Workspace, test_user.workspace_id),
        (Subscription, subscription.id),
        (LegalEntityProfile, profile.id),
        (Call, call.id),
    ]:
        assert (await db_session.execute(select(model.id).where(model.id == record_id))).scalar_one_or_none() is None
    if entrypoint == "account":
        assert (
            await db_session.execute(select(User.id).where(User.id == test_user.user.id))
        ).scalar_one_or_none() is None


async def test_archive_failure_rolls_back_operational_deletion(db_session, test_user, create_payment, monkeypatch):
    await create_payment(status=PaymentStatusEnum.SUCCEEDED)
    await db_session.commit()
    monkeypatch.setattr(
        "src.services.workspace.stage_financial_archive",
        AsyncMock(side_effect=RuntimeError("write failed")),
    )
    with pytest.raises(RuntimeError, match="write failed"):
        await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    await db_session.rollback()
    assert (await db_session.execute(select(Workspace.id).where(Workspace.id == test_user.workspace_id))).scalar_one()
    assert (
        await db_session.execute(
            select(FinancialArchive.id).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one_or_none() is None


@pytest.mark.parametrize(("paid_back", "settled"), [(10_000, True), (4_000, False)])
async def test_the_archive_holds_only_a_shortfall_that_is_still_owed(
    db_session,
    test_user,
    create_subscription,
    paid_back,
    settled,
):
    subscription = await create_subscription(
        status=SubscriptionStatusEnum.CANCELLED,
        current_period_end=utcnow() - timedelta(days=1),
    )
    await apply_balance_delta(db_session, subscription, 10_000, BalanceReasonEnum.TOPUP, {"payment_id": "topup"})
    await apply_balance_delta(
        db_session,
        subscription,
        -10_000,
        BalanceReasonEnum.PLAN_CHANGE_CHARGE,
        {"payment_id": "x"},
    )
    await apply_balance_delta(
        db_session,
        subscription,
        -10_000,
        BalanceReasonEnum.REFUND_CLAWBACK,
        {"payment_id": "topup", "scope": "topup"},
    )
    await apply_balance_delta(
        db_session,
        subscription,
        paid_back,
        BalanceReasonEnum.RENEWAL_CHARGE_REFUND,
        {"payment_id": "renewal"},
    )
    await db_session.commit()

    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()

    assert (archive.wallet_balance_minor, archive.obligations_resolved_at is not None) == (0, settled)


async def test_empty_trial_does_not_create_a_financial_identity_archive(db_session, test_user):
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    assert (
        await db_session.execute(
            select(FinancialArchive.id).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one_or_none() is None


@pytest.mark.parametrize("entrypoint", ["workspace", "account"])
async def test_enrolled_partner_terms_survive_deletion_before_the_first_order(db_session, test_user, entrypoint):
    workspace = await db_session.get(Workspace, test_user.workspace_id)
    enrolled_at = utcnow() - timedelta(days=10)
    workspace.partner_enrolled_at = enrolled_at
    await db_session.commit()

    if entrypoint == "workspace":
        assert await WorkspaceService(db_session).delete_workspace(workspace.id)
    else:
        assert (await UserService(db_session).delete_user(test_user.user.id)).workspace_deleted

    archive = (
        await db_session.scalars(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).one()
    assert archive.id != test_user.workspace_id
    assert archive.partner_enrolled_at == enrolled_at
    assert archive.partner_tier is None
    assert archive.partner_tier_below_since is None
    assert archive.contact_email == test_user.user.email
    assert archive.obligations_resolved_at is not None


@pytest.mark.parametrize("entrypoint", ["workspace", "account"])
async def test_closed_empty_partner_month_survives_operational_deletion(db_session, test_user, entrypoint):
    start = month_start(utcnow() - timedelta(days=35), CONFIG.TIMEZONE)
    end = add_months(start, 1, CONFIG.TIMEZONE)
    assert await PartnerService(db_session)._close_one_month(test_user.workspace_id, start, end, utcnow()) == 0
    assert (
        await db_session.scalars(
            select(PartnerStatement).where(PartnerStatement.partner_workspace_id == test_user.workspace_id)
        )
    ).all() == []

    if entrypoint == "workspace":
        assert await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    else:
        assert (await UserService(db_session).delete_user(test_user.user.id)).workspace_deleted

    archive = (
        await db_session.scalars(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).one()
    assert archive.partner_closed_through == end


@pytest.mark.parametrize("evidence", ["pending", "payment_review", "unresolved_receipt"])
async def test_customer_payment_evidence_holds_the_deleted_partner_archive(
    db_session,
    test_user,
    create_test_user,
    create_payment,
    evidence,
):
    customer = await create_test_user()
    payment = await create_payment(
        owner=customer,
        partner_workspace_id=test_user.workspace_id,
        status=PaymentStatusEnum.PENDING if evidence == "pending" else PaymentStatusEnum.FAILED,
        reconciliation_required=evidence == "payment_review",
        received_amount=0,
    )
    if evidence == "unresolved_receipt":
        db_session.add(
            PaymentReceipt(
                payment_id=payment.id,
                payment_provider=payment.payment_provider,
                provider_receipt_id=f"partner-held-{uuid4().hex}",
                amount_minor=1_000,
                currency=CurrencyEnum.BYN,
                recognized_minor=0,
            )
        )
    await db_session.commit()
    assert await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.scalars(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).one()
    assert archive.obligations_resolved_at is None
    with pytest.raises(FinancialObligationsUnresolved):
        await resolve_archive_obligations(db_session, test_user.workspace_id, "payment-not-settled", utcnow())
    archive.obligations_resolved_at = utcnow()
    await db_session.commit()

    result = await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)

    assert result["archives_purged"] == 0
    assert archive.obligations_resolved_at is None
    assert await db_session.get(Payment, payment.id) is not None


@pytest.mark.parametrize("country,hour", [(CountryCodeEnum.RU, 21), (CountryCodeEnum.BY, 21), (CountryCodeEnum.KZ, 19)])
def test_financial_retention_counts_complete_reporting_years(country, hour):
    before = datetime(2026, 12, 31, hour - 1, 59, tzinfo=UTC)
    after = datetime(2026, 12, 31, hour, 1, tzinfo=UTC)
    assert financial_retention_deadline(before, country) == datetime(2031, 12, 31, hour, tzinfo=UTC)
    assert financial_retention_deadline(after, country) == datetime(2032, 12, 31, hour, tzinfo=UTC)


async def test_expired_archive_purges_the_whole_closed_financial_chain_not_active_wallets(
    db_session,
    test_user,
    create_payment,
    create_subscription,
    create_test_user,
):
    subscription = await create_subscription(current_period_end=utcnow() - timedelta(days=1))
    payment = await create_payment(
        subscription_id=subscription.id,
        status=PaymentStatusEnum.SUCCEEDED,
        wallet_credit_minor=990_000,
    )
    refund = PaymentRefund(payment_id=payment.id, amount_minor=50)
    receipt = PaymentReceipt(
        payment_id=payment.id,
        payment_provider=payment.payment_provider,
        provider_receipt_id=uuid4().hex,
        amount_minor=990_000,
        recognized_minor=990_000,
        currency=payment.currency,
        resolved_at=utcnow(),
    )
    closed_entry = BalanceEntry(
        workspace_id=test_user.workspace_id,
        subscription_id=subscription.id,
        delta_minor=0,
        balance_after=0,
        reason=BalanceReasonEnum.TOPUP,
        currency=CurrencyEnum.RUB,
    )
    cycle = SubscriptionUsageCycle(
        subscription_id=subscription.id,
        starts_at=utcnow(),
        bundle_seconds_used=0,
        bundle_adjustment_seconds=0,
        debit_minor=0,
    )
    db_session.add_all([refund, receipt, closed_entry, cycle])
    await db_session.flush()
    active = await create_test_user()
    active_sub = await create_subscription(owner=active, credit_balance=50)
    active_entry = BalanceEntry(
        workspace_id=active.workspace_id,
        subscription_id=active_sub.id,
        delta_minor=50,
        balance_after=50,
        reason=BalanceReasonEnum.TOPUP,
        currency=CurrencyEnum.RUB,
    )
    db_session.add(active_entry)
    await db_session.commit()
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    assert archive.obligations_resolved_at is not None

    result = await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)

    assert result["archives_purged"] == 1
    for model, record in [
        (Payment, payment),
        (PaymentRefund, refund),
        (PaymentReceipt, receipt),
        (BalanceEntry, closed_entry),
        (SubscriptionUsageCycle, cycle),
        (FinancialArchive, archive),
    ]:
        assert (await db_session.execute(select(model.id).where(model.id == record.id))).scalar_one_or_none() is None
    assert (
        await db_session.execute(select(BalanceEntry.delta_minor).where(BalanceEntry.id == active_entry.id))
    ).scalar_one() == 50
    assert (
        await db_session.execute(select(Subscription.credit_balance).where(Subscription.id == active_sub.id))
    ).scalar_one() == 50


async def test_pending_value_blocks_purge_and_manual_resolution(db_session, test_user, create_payment):
    payment = await create_payment()
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    with pytest.raises(FinancialObligationsUnresolved):
        await resolve_archive_obligations(db_session, test_user.workspace_id, "review-1", utcnow())
    archive.obligations_resolved_at = utcnow()
    await db_session.commit()
    result = await FinancialRetentionService(db_session).purge_closed_archives(
        archive.retain_until + timedelta(days=365)
    )
    assert result["archives_purged"] == 0
    assert result["archives_unresolved"] >= 1
    assert str(test_user.workspace_id) in result["unresolved_workspace_ids"]
    assert (await db_session.execute(select(Payment.id).where(Payment.id == payment.id))).scalar_one() == payment.id


async def test_late_financial_event_reopens_resolved_archive_and_extends_retention(
    db_session,
    test_user,
    create_payment,
):
    await create_payment(status=PaymentStatusEnum.SUCCEEDED)
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    await resolve_archive_obligations(db_session, test_user.workspace_id, "bank-reviewed-1", utcnow())
    late = archive.retain_until + timedelta(days=1)

    assert await refresh_archive_obligations(db_session, test_user.workspace_id, late)
    await db_session.commit()

    assert archive.obligations_resolved_at is None
    assert archive.resolution_reference is None
    assert archive.retain_until == financial_retention_deadline(late, CountryCodeEnum.RU)
    assert (await FinancialRetentionService(db_session).purge_closed_archives(late))["archives_purged"] == 0


async def test_cleanup_rechecks_late_refund_retention_even_if_resolution_marker_is_stale(
    db_session,
    test_user,
    create_payment,
):
    payment = await create_payment(status=PaymentStatusEnum.SUCCEEDED, wallet_credit_minor=990_000)
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    expiry = archive.retain_until
    db_session.add(PaymentRefund(payment_id=payment.id, amount_minor=10, created_at=expiry - timedelta(days=1)))
    await db_session.commit()

    result = await FinancialRetentionService(db_session).purge_closed_archives(expiry)

    assert result["archives_purged"] == 0
    assert archive.retain_until > expiry


@pytest.mark.parametrize("partner_closed", [False, True])
async def test_partner_evidence_expires_only_after_both_workspaces_are_closed(
    db_session,
    test_user,
    create_test_user,
    create_payment,
    partner_closed,
):
    partner = await create_test_user()
    payment = await create_payment(
        status=PaymentStatusEnum.SUCCEEDED,
        partner_workspace_id=partner.workspace_id,
        wallet_credit_minor=990_000,
    )
    now = utcnow()
    statement = PartnerStatement(
        partner_workspace_id=partner.workspace_id,
        period_start=now - timedelta(days=30),
        period_end=now,
        currency=CurrencyEnum.RUB,
        tier=PartnerTierEnum.CONSULTANT,
        gross_commission=99_000,
        status=PartnerStatementStatusEnum.PAID,
        confirmed_at=now,
        paid_at=now,
        paid_amount=99_000,
    )
    db_session.add(statement)
    await db_session.flush()
    allocation = PartnerCommissionAllocation(
        payment_id=payment.id,
        statement_id=statement.id,
        customer_workspace_id=test_user.workspace_id,
        currency=CurrencyEnum.RUB,
        basis_minor=990_000,
        refunded_before_close_minor=0,
        rate_percent=10,
        commission_minor=99_000,
    )
    db_session.add(allocation)
    await db_session.commit()
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()

    if partner_closed:
        await WorkspaceService(db_session).delete_workspace(partner.workspace_id)
        results = [await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)]
        results.append(
            await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until + timedelta(days=1))
        )
        assert sum(result["archives_purged"] for result in results) == 2
        for model, record in [
            (Payment, payment),
            (PartnerStatement, statement),
            (PartnerCommissionAllocation, allocation),
        ]:
            assert (
                await db_session.execute(select(model.id).where(model.id == record.id))
            ).scalar_one_or_none() is None
        return

    result = await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)

    assert result["archives_purged"] == 0
    assert result["archives_held"] >= 1
    assert (
        await db_session.execute(
            select(PartnerCommissionAllocation.id).where(PartnerCommissionAllocation.id == allocation.id)
        )
    ).scalar_one() == allocation.id
    assert (await db_session.execute(select(Payment.id).where(Payment.id == payment.id))).scalar_one() == payment.id


def test_financial_metadata_retains_reconciliation_not_credentials_or_unbounded_payloads():
    phone_id = str(uuid4())
    payload = {
        "invoice_number": "INV-202609-0001",
        "document_id": "document-1",
        "provider_receipt_id": "bank-receipt-1",
        "amount_inferred_from_invoice": True,
        "qr_id": "qr-1",
        "tracking_id": "payment-1",
        "channel": "invoice",
        "credit_applied": 1_000,
        "credit_refunded": True,
        "received_amount": 2_000,
        "received_currency": "BYN",
        "status": "paid",
        "refund_id": "refund-1",
        "unknown_outcome": "timed out for private@example.com",
        PARTNER_ATTRIBUTION_CAPTURED_KEY: True,
        "error": "amount_currency_mismatch",
        "reconcile_reason": "Bad request from private@example.com",
        "token": "secret",
        "card_last_four": "1234",
        "email": "private@example.com",
        "IpAddress": "192.0.2.1",
        "purpose": "Иванов Иван",
        "redirect_url": "https://bank.example/secret",
        "payment_id": {"token": "nested"},
        "rental_compensation_pending": {
            phone_id: 37_000,
            "private@example.com": 37_000,
            str(uuid4()): -1,
            str(uuid4()): True,
            str(uuid4()): 2**63,
            str(uuid4()): {"token": "nested"},
        },
    }
    retained = retain_financial_metadata(payload)
    assert retained == {
        "invoice_number": "INV-202609-0001",
        "document_id": "document-1",
        "provider_receipt_id": "bank-receipt-1",
        "amount_inferred_from_invoice": True,
        "qr_id": "qr-1",
        "tracking_id": "payment-1",
        "channel": "invoice",
        "credit_applied": 1_000,
        "credit_refunded": True,
        "received_amount": 2_000,
        "received_currency": "BYN",
        "status": "paid",
        "refund_id": "refund-1",
        "unknown_outcome": True,
        PARTNER_ATTRIBUTION_CAPTURED_KEY: True,
        "error": "amount_currency_mismatch",
        "reconcile_reason": "provider_error",
        "rental_compensation_pending": {phone_id: 37_000},
    }
    assert retain_financial_metadata(retained) == retained
    assert payload["token"] == "secret"


async def test_failed_wrong_currency_receipt_remains_an_explicit_obligation(db_session, test_user, create_payment):
    payment = await create_payment(
        status=PaymentStatusEnum.FAILED,
        received_amount=None,
        provider_data={
            "error": "amount_currency_mismatch",
            "received_amount": 2_000,
            "received_currency": "BYN",
            "expected_amount": 990_000,
            "expected_currency": "RUB",
        },
    )
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    assert archive.obligations_resolved_at is None
    with pytest.raises(FinancialObligationsUnresolved):
        await resolve_archive_obligations(db_session, test_user.workspace_id, "unreconciled-currency", utcnow())
    result = await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)
    assert result["archives_purged"] == 0
    metadata = (await db_session.execute(select(Payment.provider_data).where(Payment.id == payment.id))).scalar_one()
    assert metadata["received_amount"] == 2_000
    assert metadata["received_currency"] == "BYN"


@pytest.mark.parametrize(
    "received,refunded,credited,service_mapped,needs_review",
    [
        (0, 0, 0, False, False),
        (1_000, 1_000, 0, False, False),
        (1_000, 0, 1_000, False, False),
        (1_000, 0, 0, True, False),
        (1_000, 0, 0, False, True),
        (1_000, 0, 500, False, True),
    ],
)
async def test_unallocated_cash_opens_review_but_external_proof_can_close_it(
    db_session,
    test_user,
    create_payment,
    received,
    refunded,
    credited,
    service_mapped,
    needs_review,
):
    now = utcnow()
    await create_payment(
        status=PaymentStatusEnum.SUCCEEDED,
        received_amount=received,
        refunded_amount=refunded,
        wallet_credit_minor=credited,
        service_period_start=now - timedelta(days=60) if service_mapped else None,
        service_period_end=now - timedelta(days=30) if service_mapped else None,
    )
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    assert (archive.obligations_resolved_at is None) == needs_review

    if needs_review:
        assert (await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until))[
            "archives_purged"
        ] == 0
        await resolve_archive_obligations(db_session, test_user.workspace_id, "bank-proof-allocated-or-returned", now)
        assert archive.resolution_reference == "bank-proof-allocated-or-returned"
        assert archive.obligations_resolved_at == now


@pytest.mark.parametrize("recognized", [0, 500, 1_000])
async def test_an_unresolved_bank_receipt_cannot_be_erased_by_resolving_the_archive(
    db_session,
    test_user,
    create_payment,
    recognized,
):
    payment = await create_payment(status=PaymentStatusEnum.SUCCEEDED, wallet_credit_minor=990_000)
    receipt = PaymentReceipt(
        payment_id=payment.id,
        payment_provider=payment.payment_provider,
        provider_receipt_id=uuid4().hex,
        amount_minor=1_000,
        recognized_minor=recognized,
        currency=CurrencyEnum.BYN,
        resolved_at=None,
    )
    db_session.add(receipt)
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    assert archive.obligations_resolved_at is None
    with pytest.raises(FinancialObligationsUnresolved):
        await resolve_archive_obligations(db_session, test_user.workspace_id, "incomplete-review", utcnow())
    archive.obligations_resolved_at = utcnow()
    await db_session.commit()

    result = await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)

    assert result["archives_purged"] == 0
    assert archive.obligations_resolved_at is None
    assert (
        await db_session.execute(select(PaymentReceipt.currency).where(PaymentReceipt.id == receipt.id))
    ).scalar_one() == CurrencyEnum.BYN


async def test_receipt_resolution_extends_retention_even_without_changing_the_parent_payment(
    db_session,
    test_user,
    create_payment,
):
    payment = await create_payment(status=PaymentStatusEnum.SUCCEEDED, wallet_credit_minor=990_000)
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    old_expiry = archive.retain_until
    resolution_date = old_expiry - timedelta(days=1)
    db_session.add(
        PaymentReceipt(
            payment_id=payment.id,
            payment_provider=payment.payment_provider,
            provider_receipt_id=uuid4().hex,
            amount_minor=1_000,
            recognized_minor=500,
            currency=CurrencyEnum.RUB,
            resolved_at=resolution_date,
            resolution_reference="bank-proof-extra-returned",
        )
    )
    await db_session.commit()

    result = await FinancialRetentionService(db_session).purge_closed_archives(old_expiry)

    assert result["archives_purged"] == 0
    assert archive.retain_until == financial_retention_deadline(resolution_date, CountryCodeEnum.RU)


@pytest.mark.parametrize("status", [PaymentStatusEnum.SUCCEEDED, PaymentStatusEnum.FAILED])
async def test_payment_review_holds_the_archive_even_without_an_unresolved_receipt(
    db_session,
    test_user,
    create_payment,
    status,
):
    payment = await create_payment(
        status=status,
        received_amount=0,
        reconciliation_required=True,
        provider_data={},
    )
    await WorkspaceService(db_session).delete_workspace(test_user.workspace_id)
    archive = (
        await db_session.execute(
            select(FinancialArchive).where(FinancialArchive.workspace_id == test_user.workspace_id)
        )
    ).scalar_one()
    assert archive.obligations_resolved_at is None
    with pytest.raises(FinancialObligationsUnresolved):
        await resolve_archive_obligations(db_session, test_user.workspace_id, "incomplete-review", utcnow())
    archive.obligations_resolved_at = utcnow()
    await db_session.commit()

    result = await FinancialRetentionService(db_session).purge_closed_archives(archive.retain_until)

    assert result["archives_purged"] == 0
    assert archive.obligations_resolved_at is None
    assert (
        await db_session.execute(select(Payment.reconciliation_required).where(Payment.id == payment.id))
    ).scalar_one() is True
