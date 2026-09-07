import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import time_machine
from sqlalchemy import delete, select
from tests.billing._spec import partner_close_write_sites, report

from src.config import CONFIG
from src.enums.billing import BalanceReasonEnum, BillingIntervalEnum, PaymentProviderEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum, WorkspaceRoleEnum
from src.enums.partner import PartnerStatementStatusEnum, PartnerTierEnum
from src.infrastructure.db import async_session_maker
from src.infrastructure.payments.base import WebhookEvent, WebhookEventType
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, PaymentRefund, Subscription
from src.models.financial_archive import FinancialArchive
from src.models.partner import PartnerCommissionAllocation, PartnerStatement, carry_out_minor, payable_minor
from src.models.user import User
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.services import partner as partner_module
from src.services.financial_retention import FinancialObligationsUnresolved, resolve_archive_obligations
from src.services.ledger import apply_balance_delta
from src.services.partner import PartnerReconciliationRequired, PartnerService, start_starter_bonus_window
from src.services.partner_tier import (
    COMMISSION_SCHEDULES,
    STARTER_BONUS_DAYS,
    CommissionSchedule,
    Tier,
    add_months,
    month_start,
)
from src.services.payment import PaymentService
from src.services.payment_metadata import PARTNER_ATTRIBUTION_CAPTURED_KEY
from src.services.user import UserService
from src.services.workspace import WorkspaceService
from src.taskiq.tasks.billing import close_partner_statements_task
from src.utils.time_utils import utcnow


def _prev_month_start(start: datetime, tz: str) -> datetime:
    return month_start(start - timedelta(days=1), tz)


def test_only_monthly_close_writes_the_partner_close_cursor():
    sites = partner_close_write_sites()
    assert sites
    assert (
        report([site for site in sites if (site.module, site.func) != ("src/services/partner.py", "_close_one_month")])
        == ""
    )


async def _make_workspace(
    db,
    name,
    partner_id=None,
    created_at=None,
    currency=CurrencyEnum.RUB,
    enrolled_days_ago=None,
):
    kwargs = {
        "name": name,
        "slug": f"{name.lower()}-{uuid4().hex[:8]}",
        "partner_id": partner_id,
        "billing_currency": currency,
    }
    if created_at is not None:
        kwargs["created_at"] = created_at
    if enrolled_days_ago is not None:
        kwargs["referral_code"] = f"REF{uuid4().hex[:9].upper()}"
        kwargs["partner_enrolled_at"] = utcnow() - timedelta(days=enrolled_days_ago)
    ws = Workspace(**kwargs)
    db.add(ws)
    await db.flush()
    return ws


async def _add_payment(
    db,
    workspace_id,
    amount,
    status=PaymentStatusEnum.SUCCEEDED,
    paid_at=None,
    currency=CurrencyEnum.RUB,
):
    db.add(
        Payment(
            amount=amount,
            currency=currency,
            status=status,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            paid_at=paid_at or utcnow(),
            workspace_id=workspace_id,
        )
    )
    await db.flush()


async def _new_workspace_id(db, user_id):
    return (
        await db.execute(select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == user_id))
    ).scalar_one()


async def test_opening_the_partner_tab_issues_a_code_without_burning_the_bonus_window(db_session):
    partner = await _make_workspace(db_session, "PartnerA")

    stats = await PartnerService(db_session).get_stats(partner.id)

    assert stats.referral_code and len(stats.referral_code) == 12
    assert partner.partner_enrolled_at is None
    assert len(stats.accrued) == 1
    default = stats.accrued[0]
    assert default.tier == PartnerTierEnum.CONSULTANT
    assert default.gross_commission == 0
    assert default.customers == []
    assert default.bonus_expires_at is None
    assert stats.statements == []


async def test_the_bonus_window_starts_at_the_first_referral(db_session):
    partner = await _make_workspace(db_session, "PartnerB")
    await PartnerService(db_session).get_stats(partner.id)

    await start_starter_bonus_window(db_session, partner.id)
    await db_session.commit()
    await db_session.refresh(partner)

    assert partner.partner_enrolled_at is not None


async def test_enrollment_is_idempotent(db_session):
    partner = await _make_workspace(db_session, "PartnerIdem", enrolled_days_ago=5)
    code, enrolled = partner.referral_code, partner.partner_enrolled_at
    await PartnerService(db_session).get_stats(partner.id)
    assert partner.referral_code == code  # existing code/enrollment never overwritten
    assert partner.partner_enrolled_at == enrolled


async def test_starter_bonus_inside_partner_window(db_session):
    partner = await _make_workspace(db_session, "PartnerB", enrolled_days_ago=10)
    old_client = await _make_workspace(
        db_session,
        "ClientOld",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=400),
    )
    await _add_payment(db_session, old_client.id, 50_000)
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.customers[0].commission == 10_000  # 10% + 10пп bonus = 20%, even for a year-old client
    assert acc.bonus_expires_at is not None
    assert acc.customers[0].share == 0.1  # base tier share; the bonus is partner-level


async def test_no_starter_bonus_after_partner_window(db_session):
    partner = await _make_workspace(db_session, "PartnerC", enrolled_days_ago=120)
    new_client = await _make_workspace(db_session, "ClientNew", partner_id=partner.id)  # created today
    await _add_payment(db_session, new_client.id, 50_000)
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.customers[0].commission == 5_000  # 10%, window closed
    assert acc.bonus_expires_at is None


async def test_starter_bonus_straddle_split(db_session):
    # Payments inside the window earn +10пп, payments after it the base rate — split exactly.
    partner = await _make_workspace(db_session, "PartnerS", enrolled_days_ago=200)
    client = await _make_workspace(
        db_session,
        "ClientS",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=300),
    )
    svc = PartnerService(db_session)
    prior_start = _prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE)
    prior_end = month_start(utcnow(), CONFIG.TIMEZONE)
    await _add_payment(db_session, client.id, 50_000, paid_at=prior_start + timedelta(days=2))  # in bonus window
    await _add_payment(db_session, client.id, 50_000, paid_at=prior_start + timedelta(days=20))  # after window
    partner.partner_enrolled_at = prior_start - timedelta(days=STARTER_BONUS_DAYS - 10)
    await db_session.commit()
    period = await svc._compute_period(
        partner.id,
        partner,
        prior_start,
        prior_end,
        as_of=prior_end,
        qualified_at=prior_end,
    )
    c = period.accrued[0].customers[0]
    assert c.month_spend == 100_000
    assert c.commission == 10_000 + 5_000  # 20% of 50000 + 10% of 50000


async def test_no_bonus_without_enrollment_date(db_session):
    # Legacy rows: referral_code present but no recorded acceptance date -> conservatively no bonus.
    partner = await _make_workspace(db_session, "PartnerL")
    partner.referral_code = "LEGACYCODE12"
    client = await _make_workspace(db_session, "ClientL", partner_id=partner.id)
    await _add_payment(db_session, client.id, 50_000)
    await db_session.flush()
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.customers[0].commission == 5_000  # 10%, no window
    assert acc.bonus_expires_at is None


async def test_get_stats_excludes_failed_payments(db_session):
    partner = await _make_workspace(db_session, "PartnerD", enrolled_days_ago=5)
    referred = await _make_workspace(db_session, "ClientY", partner_id=partner.id)
    await _add_payment(db_session, referred.id, 50_000, status=PaymentStatusEnum.FAILED)
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.gross_commission == 0
    assert acc.customers == []  # spend 0 -> not listed


async def test_excludes_cross_currency_payment_rows(db_session):
    # A payment whose currency differs from the workspace's billing currency must never be summed.
    partner = await _make_workspace(db_session, "PartnerX", enrolled_days_ago=200)
    referred = await _make_workspace(db_session, "ClientX", partner_id=partner.id, currency=CurrencyEnum.RUB)
    await _add_payment(db_session, referred.id, 50_000, currency=CurrencyEnum.KZT)  # mismatched row
    await _add_payment(db_session, referred.id, 30_000, currency=CurrencyEnum.RUB)
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.customers[0].month_spend == 30_000  # KZT row excluded from the RUB workspace


async def test_never_sums_across_currencies(db_session):
    partner = await _make_workspace(db_session, "PartnerMC", enrolled_days_ago=1)
    rub = await _make_workspace(db_session, "RubCo", partner_id=partner.id, currency=CurrencyEnum.RUB)
    kzt = await _make_workspace(db_session, "KztCo", partner_id=partner.id, currency=CurrencyEnum.KZT)
    await _add_payment(db_session, rub.id, 50_000, currency=CurrencyEnum.RUB)
    await _add_payment(db_session, kzt.id, 80_000, currency=CurrencyEnum.KZT)
    accrued = (await PartnerService(db_session).get_stats(partner.id)).accrued
    by_cur = {a.currency: a for a in accrued}
    assert set(by_cur) == {"RUB", "KZT"}  # segregated, not merged
    assert by_cur["RUB"].gross_commission == 10_000  # 20% of 50000 (partner in bonus window)
    assert by_cur["KZT"].gross_commission == 16_000  # 20% of 80000


async def test_accrued_reconciles_customer_sum(db_session):
    partner = await _make_workspace(db_session, "PartnerRec", enrolled_days_ago=200)
    old = utcnow() - timedelta(days=200)
    for i, amt in enumerate([30_000, 70_000, 0]):  # incl. a zero-spend referral (not listed, contributes 0)
        co = await _make_workspace(db_session, f"RecCo{i}", partner_id=partner.id, created_at=old)
        if amt:
            await _add_payment(db_session, co.id, amt)
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.gross_commission == sum(c.commission for c in acc.customers)
    assert acc.gross_commission == 10_000  # (30000 + 70000) * 10%


async def test_a_threshold_crossed_this_month_raises_the_rate_only_next_month(db_session):
    partner = await _make_workspace(db_session, "PartnerTier", enrolled_days_ago=200)
    big = await _make_workspace(db_session, "BigCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    await _add_payment(db_session, big.id, 300_000_00)  # active MRR = 300k₽/3 = 100 000 ₽ -> integrator
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]

    assert acc.tier == PartnerTierEnum.CONSULTANT
    assert acc.base_share == 0.10
    assert acc.active_mrr >= acc.next_threshold


async def test_month_boundary_splits_periods(db_session):
    partner = await _make_workspace(db_session, "PartnerBound", enrolled_days_ago=200)
    co = await _make_workspace(db_session, "BoundCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    cur = month_start(utcnow(), CONFIG.TIMEZONE)
    await _add_payment(db_session, co.id, 100_000, paid_at=cur - timedelta(seconds=1))  # last second of prior month
    await _add_payment(db_session, co.id, 200_000, paid_at=cur + timedelta(seconds=1))  # first second of current month
    svc = PartnerService(db_session)
    assert await svc.close_prior_month(partner.id) == 1
    stats = await svc.get_stats(partner.id)
    assert len(stats.statements) == 1
    assert stats.statements[0].gross_commission == 10_000  # prior month: 10% of 100000
    assert stats.accrued[0].gross_commission == 20_000  # current month: 10% of 200000


async def test_monthly_close_is_immutable_and_idempotent(db_session):
    partner = await _make_workspace(db_session, "PartnerF", enrolled_days_ago=200)
    referred = await _make_workspace(
        db_session,
        "ClientZ",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=200),
    )
    prior_payment_date = _prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=5)
    await _add_payment(db_session, referred.id, 100_000, paid_at=prior_payment_date)

    svc = PartnerService(db_session)
    assert await svc.close_prior_month(partner.id) == 1
    stats = await svc.get_stats(partner.id)
    s = stats.statements[0]
    assert s.status == "confirmed"
    assert s.currency == "RUB"
    assert s.gross_commission == 10_000  # consultant 10%, partner window long closed
    assert len(s.customers) == 1  # itemized line items survive the freeze
    assert s.customers[0].commission == 10_000

    # a late payment lands in the already-closed prior month -> re-close is a no-op, the statement never moves
    await _add_payment(db_session, referred.id, 500_000, paid_at=prior_payment_date + timedelta(days=1))
    assert await svc.close_prior_month(partner.id) == 0
    stats2 = await svc.get_stats(partner.id)
    assert len(stats2.statements) == 1
    assert stats2.statements[0].gross_commission == 10_000


async def test_get_stats_never_writes_statements(db_session):
    # The monthly close task owns statement creation; the read path must stay a pure read.
    partner = await _make_workspace(db_session, "PartnerRead", enrolled_days_ago=200)
    co = await _make_workspace(db_session, "ReadCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    await _add_payment(
        db_session,
        co.id,
        100_000,
        paid_at=_prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE),
    )
    stats = await PartnerService(db_session).get_stats(partner.id)
    assert stats.statements == []  # prior month has commission, but only the close task may freeze it


async def test_close_partner_statements_task_covers_all_partners(db_session):
    prior_date = _prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3)
    for name in ("TaskP1", "TaskP2"):
        partner = await _make_workspace(db_session, name, enrolled_days_ago=200)
        client = await _make_workspace(
            db_session,
            f"{name}Client",
            partner_id=partner.id,
            created_at=utcnow() - timedelta(days=200),
        )
        await _add_payment(db_session, client.id, 100_000, paid_at=prior_date)

    result = await close_partner_statements_task()
    assert result["failed"] == 0
    assert result["statements_created"] == 2


async def test_close_task_finds_partner_after_the_last_referred_customer_was_deleted(db_session):
    prior_date = _prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3)
    partner = await _make_workspace(db_session, "RetainedTaskPartner", enrolled_days_ago=200)
    client = await _make_workspace(db_session, "DeletedTaskClient", partner_id=partner.id)
    payment = Payment(
        workspace_id=client.id,
        partner_workspace_id=partner.id,
        amount=100_000,
        received_amount=100_000,
        currency=CurrencyEnum.RUB,
        status=PaymentStatusEnum.SUCCEEDED,
        payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        paid_at=prior_date,
    )
    db_session.add(payment)
    await db_session.flush()
    await db_session.delete(client)
    await db_session.commit()
    result = await close_partner_statements_task()
    assert result["failed"] == 0
    assert result["statements_created"] == 1
    allocation = (
        await db_session.execute(
            select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.payment_id == payment.id)
        )
    ).scalar_one()
    assert allocation.commission_minor == 10_000


async def test_close_partner_statements_task_one_failure_does_not_stop_others(db_session, monkeypatch):
    prior_date = _prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3)
    partners = []
    for name in ("FailP1", "FailP2"):
        partner = await _make_workspace(db_session, name, enrolled_days_ago=200)
        client = await _make_workspace(
            db_session,
            f"{name}Client",
            partner_id=partner.id,
            created_at=utcnow() - timedelta(days=200),
        )
        await _add_payment(db_session, client.id, 100_000, paid_at=prior_date)
        partners.append(partner)
    # get_db rolls the session back when a task raises — commit so the poison can't wipe the fixtures.
    await db_session.commit()

    real_close = partner_module.PartnerService.close_prior_month
    poisoned_id = partners[0].id

    async def _poisoned_close(self, partner_workspace_id):
        if partner_workspace_id == poisoned_id:
            raise RuntimeError("boom")
        return await real_close(self, partner_workspace_id)

    monkeypatch.setattr(partner_module.PartnerService, "close_prior_month", _poisoned_close)

    result = await close_partner_statements_task()
    assert (result["partners"], result["failed"], result["statements_created"]) == (2, 1, 1)


async def test_create_user_valid_ref_sets_partner_id(db_session):
    partner = await _make_workspace(db_session, "PartnerE")
    partner.referral_code = "TESTREFCODE1"
    await db_session.flush()
    user = await UserService(db_session).create_user(
        email="newref@example.com",
        password="password123",
        referral_code="TESTREFCODE1",
    )
    new_ws = await db_session.get(Workspace, await _new_workspace_id(db_session, user.id))
    assert new_ws.partner_id == partner.id


async def test_create_user_unknown_ref_is_null(db_session):
    user = await UserService(db_session).create_user(
        email="noref@example.com",
        password="password123",
        referral_code="DOESNOTEXIST999",
    )
    new_ws = await db_session.get(Workspace, await _new_workspace_id(db_session, user.id))
    assert new_ws.partner_id is None


async def test_close_catches_up_missed_months(db_session):
    partner = await _make_workspace(db_session, "PartnerCatchup", enrolled_days_ago=200)
    co = await _make_workspace(
        db_session,
        "CatchupCo",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=200),
    )
    cur = month_start(utcnow(), CONFIG.TIMEZONE)
    m1 = _prev_month_start(cur, CONFIG.TIMEZONE)  # prior month
    m2 = _prev_month_start(m1, CONFIG.TIMEZONE)  # two months ago — its close was "missed"
    await _add_payment(db_session, co.id, 100_000, paid_at=m2 + timedelta(days=2))
    await _add_payment(db_session, co.id, 200_000, paid_at=m1 + timedelta(days=2))

    svc = PartnerService(db_session)
    assert await svc.close_prior_month(partner.id) == 2  # both unclosed months frozen in one run
    by_period = {s.period_start: s.gross_commission for s in (await svc.get_stats(partner.id)).statements}
    assert by_period == {m2: 10_000, m1: 20_000}
    assert await svc.close_prior_month(partner.id) == 0


async def test_mark_statement_paid_rejects_out_of_range(db_session):
    partner = await _make_workspace(db_session, "PartnerPay", enrolled_days_ago=200)
    co = await _make_workspace(db_session, "PayCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    await _add_payment(
        db_session,
        co.id,
        100_000,
        paid_at=_prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3),
    )
    svc = PartnerService(db_session)
    await svc.close_prior_month(partner.id)
    stmt = (
        await db_session.execute(select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner.id))
    ).scalar_one()
    assert stmt.gross_commission == 10_000

    with pytest.raises(ValueError, match="paid_amount_out_of_range"):
        await svc.mark_statement_paid(stmt.id, 10_001)  # over owed (typo)
    with pytest.raises(ValueError, match="paid_amount_out_of_range"):
        await svc.mark_statement_paid(stmt.id, -1)  # negative
    paid = await svc.mark_statement_paid(stmt.id, 7_500)
    assert paid.status == PartnerStatementStatusEnum.PAID
    assert paid.paid_amount == 7_500


async def test_refund_nets_out_of_commission(db_session):
    partner = await _make_workspace(db_session, "PartnerRefund", enrolled_days_ago=200)
    co = await _make_workspace(db_session, "RefundCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    await _add_payment(db_session, co.id, 100_000)  # current month
    payment = (await db_session.execute(select(Payment).where(Payment.workspace_id == co.id))).scalar_one()
    payment.refunded_amount = 40_000  # partial refund
    db_session.add(PaymentRefund(payment_id=payment.id, amount_minor=40_000, provider_refund_id=None))
    await db_session.flush()
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.gross_commission == 6_000  # 10% of net 60_000, not gross 100_000


async def test_record_refund_caps_at_amount(db_session):
    co = await _make_workspace(db_session, "RecordRefundCo")
    db_session.add(
        Payment(
            amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_transaction_id="txn-refund-1",
            paid_at=utcnow(),
            workspace_id=co.id,
        )
    )
    await db_session.flush()
    svc = PaymentService(db_session)
    p = await svc.record_refund(PaymentProviderEnum.TOCHKA_BUSINESS, "txn-refund-1", 30_000, "partial-refund")
    assert p.refunded_amount == 30_000 and p.refunded_at is not None
    p = await svc.record_refund(PaymentProviderEnum.TOCHKA_BUSINESS, "txn-refund-1", 999_999, "remaining-refund")
    assert p.refunded_amount == 100_000
    assert await svc.record_refund(PaymentProviderEnum.TOCHKA_BUSINESS, "txn-missing", 1_000, "unknown-refund") is None
    with pytest.raises(ValueError, match="refunded_amount_must_be_positive"):
        await svc.record_refund(PaymentProviderEnum.TOCHKA_BUSINESS, "txn-refund-1", 0, "zero-refund")


async def test_record_refund_claws_back_topup_balance(db_session, test_user, create_subscription):
    await create_subscription(credit_balance=70_000)
    db_session.add(
        Payment(
            amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id="txn-topup-clawback",
            paid_at=utcnow(),
            workspace_id=test_user.workspace_id,
            plan_id=None,
        )
    )
    await db_session.flush()
    svc = PaymentService(db_session)
    await svc.record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-topup-clawback", 100_000, "topup-refund")
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.credit_balance == 0  # 70k balance < 100k refund → clamped at 0
    events = (
        (await db_session.execute(select(BalanceEntry).where(BalanceEntry.workspace_id == test_user.workspace_id)))
        .scalars()
        .all()
    )
    assert [(e.reason, e.delta_minor) for e in events] == [(BalanceReasonEnum.REFUND_CLAWBACK, -70_000)]


async def test_record_refund_claws_back_plan_payment_credit(
    db_session,
    test_user,
    create_subscription,
    test_billing_plan,
):
    sub = await create_subscription(credit_balance=0)
    payment = Payment(
        amount=30_000,
        received_amount=30_000,
        currency=CurrencyEnum.RUB,
        status=PaymentStatusEnum.SUCCEEDED,
        payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
        provider_transaction_id="txn-plan-refund",
        paid_at=utcnow(),
        workspace_id=test_user.workspace_id,
        subscription_id=sub.id,
        plan_id=test_billing_plan.id,
        service_period_start=sub.current_period_start,
        service_period_end=sub.current_period_end,
    )
    db_session.add(payment)
    await db_session.flush()
    sub.funding_payment_id = payment.id
    await apply_balance_delta(db_session, sub, 30_000, BalanceReasonEnum.TOPUP)
    await apply_balance_delta(
        db_session, sub, 20_000, BalanceReasonEnum.PLAN_CHANGE_CREDIT, {"payment_id": str(payment.id)}
    )
    svc = PaymentService(db_session)
    await svc.record_refund(PaymentProviderEnum.CLOUDPAYMENTS, "txn-plan-refund", 30_000, "plan-refund")
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.credit_balance == 30_000


async def test_a_refund_after_the_month_closes_is_clawed_back_from_the_next_statement(
    db_session,
    test_user,
    create_test_user,
    create_payment,
):
    partner = test_user
    referred = await create_test_user()
    referred_ws = await db_session.get(Workspace, referred.workspace_id)
    referred_ws.partner_id = partner.workspace_id
    march = datetime(2027, 3, 20, tzinfo=UTC)
    paid = await create_payment(
        owner=referred,
        amount=100_000_00,
        status=PaymentStatusEnum.SUCCEEDED,
        paid_at=march,
    )
    await db_session.commit()

    service = PartnerService(db_session)
    partner_ws = await db_session.get(Workspace, partner.workspace_id)
    with time_machine.travel(datetime(2027, 4, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner.workspace_id) == 1
        earned = (await service.get_stats(partner.workspace_id)).statements[0]

    paid.refunded_amount = paid.amount
    paid.refunded_at = datetime(2027, 4, 5, tzinfo=UTC)
    db_session.add(
        PaymentRefund(
            payment_id=paid.id,
            amount_minor=paid.amount,
            provider_refund_id=None,
            created_at=datetime(2027, 4, 5, tzinfo=UTC),
        )
    )
    await db_session.commit()

    april = await service._compute_period(
        partner_ws.id,
        partner_ws,
        datetime(2027, 4, 1, tzinfo=UTC),
        datetime(2027, 5, 1, tzinfo=UTC),
        as_of=datetime(2027, 5, 1, tzinfo=UTC),
        qualified_at=datetime(2027, 5, 1, tzinfo=UTC),
    )

    assert earned.gross_commission > 0
    assert april.accrued[0].gross_commission == -earned.gross_commission


async def test_crossing_a_tier_mid_month_pays_the_old_rate_for_that_month(
    db_session,
    test_user,
    create_test_user,
    create_payment,
):
    partner = test_user
    referred = await create_test_user()
    referred_ws = await db_session.get(Workspace, referred.workspace_id)
    referred_ws.partner_id = partner.workspace_id
    await create_payment(
        owner=referred,
        amount=300_000_00,
        status=PaymentStatusEnum.SUCCEEDED,
        paid_at=datetime(2027, 3, 20, tzinfo=UTC),
    )
    await db_session.commit()

    partner_ws = await db_session.get(Workspace, partner.workspace_id)
    march = await PartnerService(db_session)._compute_period(
        partner_ws.id,
        partner_ws,
        datetime(2027, 3, 1, tzinfo=UTC),
        datetime(2027, 4, 1, tzinfo=UTC),
        as_of=datetime(2027, 4, 1, tzinfo=UTC),
        qualified_at=datetime(2027, 3, 1, tzinfo=UTC),
    )

    assert march.accrued[0].tier == PartnerTierEnum.CONSULTANT
    assert march.accrued[0].gross_commission == 300_000_00 // 10


async def test_a_level_is_held_for_three_calendar_months_after_the_revenue_falls_away(db_session):
    partner = await _make_workspace(db_session, "PartnerHold", created_at=datetime(2027, 1, 1, tzinfo=UTC))
    client = await _make_workspace(
        db_session,
        "ClientHold",
        partner_id=partner.id,
        created_at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    await _add_payment(db_session, client.id, 300_000_00, paid_at=datetime(2027, 2, 15, tzinfo=UTC))
    for month in range(3, 10):
        await _add_payment(db_session, client.id, 1_000_00, paid_at=datetime(2027, month, 10, tzinfo=UTC))
    await db_session.commit()

    with time_machine.travel(datetime(2027, 10, 1, tzinfo=UTC), tick=False):
        await PartnerService(db_session).close_prior_month(partner.id)

    statements = (
        (await db_session.execute(select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner.id)))
        .scalars()
        .all()
    )
    by_month = {s.period_start.astimezone(ZoneInfo(CONFIG.TIMEZONE)).month: s.tier for s in statements}

    assert by_month == {
        2: PartnerTierEnum.CONSULTANT,
        3: PartnerTierEnum.INTEGRATOR,
        4: PartnerTierEnum.INTEGRATOR,
        5: PartnerTierEnum.INTEGRATOR,
        6: PartnerTierEnum.INTEGRATOR,
        7: PartnerTierEnum.INTEGRATOR,
        8: PartnerTierEnum.INTEGRATOR,
        9: PartnerTierEnum.CONSULTANT,
    }
    await db_session.refresh(partner)
    assert partner.partner_tier == PartnerTierEnum.CONSULTANT
    assert partner.partner_tier_below_since is None


async def test_a_weaker_currency_never_inherits_the_tier_another_currency_earned(db_session):
    partner = await _make_workspace(db_session, "PartnerMulti", created_at=datetime(2027, 1, 1, tzinfo=UTC))
    rub = await _make_workspace(db_session, "RubCo", partner_id=partner.id, created_at=datetime(2027, 1, 1, tzinfo=UTC))
    kzt = await _make_workspace(
        db_session,
        "KztCo",
        partner_id=partner.id,
        created_at=datetime(2027, 1, 1, tzinfo=UTC),
        currency=CurrencyEnum.KZT,
    )
    await _add_payment(db_session, rub.id, 300_000_00, paid_at=datetime(2027, 2, 15, tzinfo=UTC))
    for month in (3, 4, 5, 6, 7):
        await _add_payment(db_session, rub.id, 1_000_00, paid_at=datetime(2027, month, 10, tzinfo=UTC))
        await _add_payment(
            db_session,
            kzt.id,
            5_000_00,
            paid_at=datetime(2027, month, 10, tzinfo=UTC),
            currency=CurrencyEnum.KZT,
        )
    await db_session.commit()

    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        await PartnerService(db_session).close_prior_month(partner.id)

    statements = (
        (await db_session.execute(select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner.id)))
        .scalars()
        .all()
    )
    by_period = {}
    for s in statements:
        by_period.setdefault(s.period_start.astimezone(ZoneInfo(CONFIG.TIMEZONE)).month, {})[s.currency] = s.tier

    mixed = {month: tiers for month, tiers in by_period.items() if len(set(tiers.values())) > 1}

    assert mixed == {}


async def test_a_month_with_no_commission_still_persists_the_protection_clock(db_session):
    partner = await _make_workspace(db_session, "PartnerQuiet", created_at=datetime(2027, 1, 1, tzinfo=UTC))
    client = await _make_workspace(
        db_session,
        "QuietCo",
        partner_id=partner.id,
        created_at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    await _add_payment(db_session, client.id, 300_000_00, paid_at=datetime(2027, 2, 15, tzinfo=UTC))
    await _add_payment(db_session, client.id, 1_000_00, paid_at=datetime(2027, 3, 10, tzinfo=UTC))
    await db_session.commit()

    with time_machine.travel(datetime(2027, 6, 1, tzinfo=UTC), tick=False):
        await PartnerService(db_session).close_prior_month(partner.id)

    fresh = await db_session.get(Workspace, partner.id, populate_existing=True)

    assert fresh.partner_tier == PartnerTierEnum.INTEGRATOR
    assert fresh.partner_tier_below_since is not None


async def test_the_dashboard_shows_the_rate_the_close_will_actually_freeze(db_session):
    partner = await _make_workspace(db_session, "PartnerLive", created_at=utcnow() - timedelta(days=300))
    client = await _make_workspace(
        db_session,
        "LiveCo",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=300),
    )
    month_start_now = month_start(utcnow(), CONFIG.TIMEZONE)
    await _add_payment(db_session, client.id, 300_000_00, paid_at=month_start_now + timedelta(hours=1))
    await db_session.commit()

    stats = await PartnerService(db_session).get_stats(partner.id)
    shown = stats.accrued[0]

    period = await PartnerService(db_session)._compute_period(
        partner.id,
        partner,
        month_start_now,
        add_months(month_start_now, 1, CONFIG.TIMEZONE),
        as_of=add_months(month_start_now, 1, CONFIG.TIMEZONE),
        qualified_at=month_start_now,
    )

    assert (shown.tier, shown.base_share) == (period.accrued[0].tier, period.accrued[0].base_share)
    assert shown.gross_commission == period.accrued[0].gross_commission


async def test_crossing_a_threshold_notifies_the_partner_once(db_session):
    partner = await _make_workspace(db_session, "PartnerPromoted", created_at=datetime(2027, 1, 1, tzinfo=UTC))
    owner = User(email=f"promoted-{uuid4().hex[:8]}@example.com", password_hash="x")
    db_session.add(owner)
    await db_session.flush()
    db_session.add(
        WorkspaceMembership(
            workspace_id=partner.id,
            user_id=owner.id,
            role=WorkspaceRoleEnum.OWNER,
            joined_at=utcnow(),
        )
    )
    client = await _make_workspace(
        db_session,
        "PromotedCo",
        partner_id=partner.id,
        created_at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    await _add_payment(db_session, client.id, 300_000_00, paid_at=datetime(2027, 2, 15, tzinfo=UTC))
    await _add_payment(db_session, client.id, 1_000_00, paid_at=datetime(2027, 3, 10, tzinfo=UTC))
    await db_session.commit()

    with (
        patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as notify,
        time_machine.travel(datetime(2027, 4, 1, tzinfo=UTC), tick=False),
    ):
        await PartnerService(db_session).close_prior_month(partner.id)

    promoted = [c for c in notify.await_args_list if c.kwargs["event"] == "partner_tier_promoted"]
    assert len(promoted) == 1
    assert promoted[0].kwargs["user_id"] == str(owner.id)
    assert "Интегратор" in promoted[0].kwargs["body_text"]


async def test_the_first_close_at_the_entry_level_is_not_announced_as_a_promotion(db_session):
    partner = await _make_workspace(db_session, "PartnerEntry", enrolled_days_ago=200)
    client = await _make_workspace(
        db_session,
        "EntryCo",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=200),
    )
    await _add_payment(
        db_session,
        client.id,
        1_000_00,
        paid_at=_prev_month_start(month_start(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE),
    )
    await db_session.commit()

    with patch("src.taskiq.tasks.notification.dispatch_notification_task.kiq", new_callable=AsyncMock) as notify:
        await PartnerService(db_session).close_prior_month(partner.id)

    assert all(c.kwargs["event"] != "partner_tier_promoted" for c in notify.await_args_list)


async def test_a_second_partial_refund_claws_back_only_its_own_amount(
    db_session,
    test_user,
    create_test_user,
    create_payment,
):
    partner = test_user
    referred = await create_test_user()
    referred_ws = await db_session.get(Workspace, referred.workspace_id)
    referred_ws.partner_id = partner.workspace_id
    paid = await create_payment(
        owner=referred,
        amount=100_000,
        status=PaymentStatusEnum.SUCCEEDED,
        paid_at=datetime(2027, 2, 20, tzinfo=UTC),
    )
    db_session.add(
        PaymentRefund(
            payment_id=paid.id,
            amount_minor=30_000,
            provider_refund_id=None,
            created_at=datetime(2027, 3, 5, tzinfo=UTC),
        )
    )
    db_session.add(
        PaymentRefund(
            payment_id=paid.id,
            amount_minor=20_000,
            provider_refund_id=None,
            created_at=datetime(2027, 4, 5, tzinfo=UTC),
        )
    )
    paid.refunded_amount = 50_000
    await db_session.commit()

    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 4, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner.workspace_id) == 2
    partner_ws = await db_session.get(Workspace, partner.workspace_id)
    april = await service._compute_period(
        partner_ws.id,
        partner_ws,
        datetime(2027, 4, 1, tzinfo=UTC),
        datetime(2027, 5, 1, tzinfo=UTC),
        as_of=datetime(2027, 5, 1, tzinfo=UTC),
        qualified_at=datetime(2027, 5, 1, tzinfo=UTC),
    )

    assert april.accrued[0].gross_commission == -2_000


async def test_recomputing_a_closed_period_ignores_refunds_that_landed_after_it(
    db_session,
    test_user,
    create_test_user,
    create_payment,
):
    partner = test_user
    referred = await create_test_user()
    referred_ws = await db_session.get(Workspace, referred.workspace_id)
    referred_ws.partner_id = partner.workspace_id
    paid = await create_payment(
        owner=referred,
        amount=100_000,
        status=PaymentStatusEnum.SUCCEEDED,
        paid_at=datetime(2027, 2, 20, tzinfo=UTC),
    )
    db_session.add(
        PaymentRefund(
            payment_id=paid.id,
            amount_minor=40_000,
            provider_refund_id=None,
            created_at=datetime(2027, 3, 5, tzinfo=UTC),
        )
    )
    paid.refunded_amount = 40_000
    await db_session.commit()

    service = PartnerService(db_session)
    partner_ws = await db_session.get(Workspace, partner.workspace_id)
    february = await service._compute_period(
        partner_ws.id,
        partner_ws,
        datetime(2027, 2, 1, tzinfo=UTC),
        datetime(2027, 3, 1, tzinfo=UTC),
        as_of=datetime(2027, 3, 1, tzinfo=UTC),
        qualified_at=datetime(2027, 3, 1, tzinfo=UTC),
    )

    assert february.accrued[0].gross_commission == 10_000


def _statement(gross: int, carry_in: int) -> PartnerStatement:
    return PartnerStatement(
        partner_workspace_id=uuid4(),
        period_start=utcnow(),
        period_end=utcnow(),
        currency=CurrencyEnum.RUB,
        tier=PartnerTierEnum.CONSULTANT,
        gross_commission=gross,
        carry_in_minor=carry_in,
        line_items=[],
        status=PartnerStatementStatusEnum.CONFIRMED,
        confirmed_at=utcnow(),
    )


def test_a_month_the_partner_owes_us_pays_zero_and_carries_the_debt_forward():
    owed = _statement(gross=-7_000, carry_in=0)
    assert payable_minor(owed) == 0
    assert carry_out_minor(owed) == -7_000

    partly_worked_off = _statement(gross=4_000, carry_in=-7_000)
    assert payable_minor(partly_worked_off) == 0
    assert carry_out_minor(partly_worked_off) == -3_000

    cleared = _statement(gross=10_000, carry_in=-7_000)
    assert payable_minor(cleared) == 3_000
    assert carry_out_minor(cleared) == 0


async def test_closing_a_month_carries_the_previous_months_debt_into_it(db_session):
    partner = await _make_workspace(db_session, "PartnerCarry", enrolled_days_ago=400)
    referred = await _make_workspace(
        db_session,
        "CarryCo",
        partner_id=partner.id,
        created_at=utcnow() - timedelta(days=400),
    )
    this_month = month_start(utcnow(), CONFIG.TIMEZONE)
    last_month = _prev_month_start(this_month, CONFIG.TIMEZONE)
    two_months_ago = _prev_month_start(last_month, CONFIG.TIMEZONE)

    db_session.add(
        PartnerStatement(
            partner_workspace_id=partner.id,
            period_start=two_months_ago,
            period_end=last_month,
            currency=CurrencyEnum.RUB,
            tier=PartnerTierEnum.CONSULTANT,
            gross_commission=-6_000,
            carry_in_minor=0,
            line_items=[],
            status=PartnerStatementStatusEnum.PAID,
            paid_amount=0,
            paid_at=utcnow(),
            confirmed_at=utcnow(),
        )
    )
    await _add_payment(db_session, referred.id, 100_000, paid_at=last_month + timedelta(days=5))
    await db_session.commit()

    assert await PartnerService(db_session).close_prior_month(partner.id) == 1

    closed = (
        await db_session.execute(
            select(PartnerStatement).where(
                PartnerStatement.partner_workspace_id == partner.id,
                PartnerStatement.period_start == last_month,
            )
        )
    ).scalar_one()

    assert closed.gross_commission == 10_000
    assert closed.carry_in_minor == -6_000
    assert payable_minor(closed) == 4_000


@pytest.mark.parametrize("currency", [CurrencyEnum.RUB, CurrencyEnum.BYN, CurrencyEnum.KZT])
@pytest.mark.parametrize(
    "received,metadata,expected",
    [
        (50_000, None, 5_000),
        (0, None, 0),
        (50_000, {"amount_paid": 75_000}, 5_000),
        (None, {"amount_paid": 50_000}, 5_000),
        (None, {"amount_paid": "50000"}, 5_000),
        (None, None, 10_000),
    ],
)
async def test_commission_and_active_mrr_use_received_money(db_session, currency, received, metadata, expected):
    with time_machine.travel(datetime(2027, 7, 20, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "CashPartner", currency=currency)
        client = await _make_workspace(db_session, "CashClient", partner_id=partner.id, currency=currency)
        db_session.add(
            Payment(
                workspace_id=client.id,
                amount=100_000,
                received_amount=received,
                currency=currency,
                status=PaymentStatusEnum.SUCCEEDED,
                payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
                paid_at=utcnow() - timedelta(days=1),
                provider_data=metadata,
            )
        )
        await db_session.commit()
        stats = await PartnerService(db_session).get_stats(partner.id)

    assert stats.accrued[0].currency == currency.value
    assert stats.accrued[0].gross_commission == expected
    assert stats.accrued[0].active_mrr == expected * 10 // 3


async def test_a_partial_wire_topup_earns_commission_only_on_its_wallet_credit(
    db_session,
    test_user,
    create_subscription,
    create_payment,
    monkeypatch,
):
    monkeypatch.setattr("src.services.payment_settlement.on_payment_credited", AsyncMock())
    partner = await _make_workspace(db_session, "WirePartner")
    client = await db_session.get(Workspace, test_user.workspace_id)
    client.partner_id = partner.id
    sub = await create_subscription()
    payment = await create_payment(amount=100_000, payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS)
    await db_session.commit()

    await PaymentService(db_session)._handle_payment_succeeded(
        WebhookEvent(
            WebhookEventType.PAYMENT_SUCCEEDED,
            "partial-partner-payment",
            50_000,
            "RUB",
            {"payment_id": str(payment.id)},
        ),
        PaymentProviderEnum.TOCHKA_BUSINESS,
        skip_cross_check=True,
    )
    await db_session.refresh(sub)
    stats = await PartnerService(db_session).get_stats(partner.id)

    assert sub.credit_balance == 50_000
    assert stats.accrued[0].gross_commission == 5_000


@pytest.mark.parametrize("refund_month", [8, 11])
async def test_a_refund_reverses_the_frozen_bonus_even_after_the_schedule_changes(db_session, refund_month):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "FrozenBonus", enrolled_days_ago=5)
        client = await _make_workspace(db_session, "FrozenBonusClient", partner_id=partner.id)
        await _add_payment(db_session, client.id, 100_000)
        await db_session.commit()
    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner.id) == 1
        original = (await service.get_stats(partner.id)).statements[0]
    allocation = (
        await db_session.execute(
            select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.customer_workspace_id == client.id)
        )
    ).scalar_one()
    assert (allocation.basis_minor, allocation.rate_percent, allocation.commission_minor) == (100_000, 20, 20_000)

    revised = CommissionSchedule(
        effective_from=datetime(2027, 8, 1, tzinfo=UTC),
        tiers=tuple(Tier(t.key, t.pct // 2, t.threshold_minor) for t in COMMISSION_SCHEDULES[0].tiers),
        starter_bonus_pct=0,
    )
    db_session.add(
        PaymentRefund(
            payment_id=allocation.payment_id,
            amount_minor=100_000,
            provider_refund_id=None,
            created_at=datetime(2027, refund_month, 15, tzinfo=UTC),
        )
    )
    await db_session.commit()
    with (
        patch("src.services.partner_tier.COMMISSION_SCHEDULES", (*COMMISSION_SCHEDULES, revised)),
        time_machine.travel(datetime(2027, refund_month + 1, 1, tzinfo=UTC), tick=False),
    ):
        assert await service.close_prior_month(partner.id) == 1
        assert await service.close_prior_month(partner.id) == 0
        stats = await service.get_stats(partner.id)

    reversal = stats.statements[0]
    assert reversal.gross_commission == -20_000
    assert reversal.payable_minor == 0
    assert reversal.paid_amount == 0
    assert stats.statements[-1] == original
    await db_session.refresh(allocation)
    assert (allocation.rate_percent, allocation.commission_minor) == (20, 20_000)


async def test_partial_refunds_reverse_only_the_commission_remaining_after_the_original_close(db_session):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "NetBasis", enrolled_days_ago=5)
        client = await _make_workspace(db_session, "NetBasisClient", partner_id=partner.id)
        await _add_payment(db_session, client.id, 100_000)
        payment = (await db_session.execute(select(Payment).where(Payment.workspace_id == client.id))).scalar_one()
        db_session.add_all(
            [
                PaymentRefund(
                    payment_id=payment.id,
                    amount_minor=amount,
                    provider_refund_id=None,
                    created_at=datetime(2027, month, 20, tzinfo=UTC),
                )
                for month, amount in [(7, 30_000), (8, 20_000), (9, 50_000)]
            ]
        )
        await db_session.commit()

    with time_machine.travel(datetime(2027, 10, 1, tzinfo=UTC), tick=False):
        service = PartnerService(db_session)
        assert await service.close_prior_month(partner.id) == 3
        stats = await service.get_stats(partner.id)

    assert [s.gross_commission for s in reversed(stats.statements)] == [14_000, -4_000, -10_000]
    assert sum(s.gross_commission for s in stats.statements) == 0


async def test_split_kopeck_refunds_cannot_reverse_more_than_the_frozen_commission(db_session):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "SmallBasis")
        client = await _make_workspace(db_session, "SmallBasisClient", partner_id=partner.id)
        await _add_payment(db_session, client.id, 6)
        payment = (await db_session.execute(select(Payment).where(Payment.workspace_id == client.id))).scalar_one()
        db_session.add_all(
            [
                PaymentRefund(
                    payment_id=payment.id,
                    amount_minor=2,
                    provider_refund_id=None,
                    created_at=datetime(2027, month, 20, tzinfo=UTC),
                )
                for month in (8, 9, 10)
            ]
        )
        await db_session.commit()

    with time_machine.travel(datetime(2027, 11, 1, tzinfo=UTC), tick=False):
        service = PartnerService(db_session)
        assert await service.close_prior_month(partner.id) == 4
        stats = await service.get_stats(partner.id)

    assert [s.gross_commission for s in reversed(stats.statements)] == [1, 0, -1, 0]
    assert stats.statements[0].carry_in_minor == -1
    assert sum(s.gross_commission for s in stats.statements) == 0


async def test_payment_allocations_preserve_customer_level_rounding(db_session):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "SplitBasis")
        client = await _make_workspace(db_session, "SplitBasisClient", partner_id=partner.id)
        await _add_payment(db_session, client.id, 5)
        await _add_payment(db_session, client.id, 5)
        await db_session.commit()
    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        service = PartnerService(db_session)
        assert await service.close_prior_month(partner.id) == 1
        stats = await service.get_stats(partner.id)
    allocations = (
        await db_session.scalars(
            select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.customer_workspace_id == client.id)
        )
    ).all()

    assert len(allocations) == 2
    assert sorted(a.commission_minor for a in allocations) == [0, 1]
    assert stats.statements[0].gross_commission == 1


async def test_a_legacy_refund_requires_reconciliation_without_rewriting_a_finalized_statement(db_session):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "LegacyAllocation", enrolled_days_ago=5)
        client = await _make_workspace(db_session, "LegacyAllocationClient", partner_id=partner.id)
        await _add_payment(db_session, client.id, 100_000)
        payment = (await db_session.execute(select(Payment).where(Payment.workspace_id == client.id))).scalar_one()
        july = month_start(utcnow(), CONFIG.TIMEZONE)
        original = PartnerStatement(
            partner_workspace_id=partner.id,
            period_start=july,
            period_end=add_months(july, 1, CONFIG.TIMEZONE),
            currency=CurrencyEnum.RUB,
            tier=PartnerTierEnum.CONSULTANT,
            gross_commission=20_000,
            carry_in_minor=0,
            line_items=[],
            status=PartnerStatementStatusEnum.PAID,
            confirmed_at=utcnow(),
            paid_at=utcnow(),
            paid_amount=20_000,
        )
        db_session.add(original)
        db_session.add(
            PaymentRefund(
                payment_id=payment.id,
                amount_minor=100_000,
                provider_refund_id=None,
                created_at=datetime(2027, 8, 15, tzinfo=UTC),
            )
        )
        await db_session.commit()

    with time_machine.travel(datetime(2027, 8, 20, tzinfo=UTC), tick=False):
        stats = await PartnerService(db_session).get_stats(partner.id)
        assert stats.accrued[0].unresolved_refunds == 1
        assert stats.accrued[0].gross_commission == 0
    with (
        time_machine.travel(datetime(2027, 9, 1, tzinfo=UTC), tick=False),
        pytest.raises(PartnerReconciliationRequired) as raised,
    ):
        await PartnerService(db_session).close_prior_month(partner.id)

    assert raised.value.args == ((payment.id,),)
    await db_session.refresh(partner)
    assert partner.partner_closed_through is None
    await db_session.refresh(original)
    assert (original.gross_commission, original.paid_amount) == (20_000, 20_000)
    assert (
        await db_session.scalars(
            select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.payment_id == payment.id)
        )
    ).all() == []
    with time_machine.travel(datetime(2027, 9, 20, tzinfo=UTC), tick=False):
        stats = await PartnerService(db_session).get_stats(partner.id)
        assert stats.accrued[0].unresolved_refunds == 1


async def test_stamped_partner_attribution_survives_customer_deletion_before_close(db_session):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "RetainedPartner")
        client = await _make_workspace(db_session, "RetainedClient", partner_id=partner.id)
        customer_id = client.id
        payment = Payment(
            workspace_id=customer_id,
            partner_workspace_id=partner.id,
            amount=100_000,
            received_amount=50_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            paid_at=utcnow(),
        )
        db_session.add(payment)
        await db_session.commit()
        await db_session.delete(client)
        await db_session.commit()

    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner.id) == 1
        original = (await service.get_stats(partner.id)).statements[0]
    assert original.period_key == "2027-07"
    assert original.gross_commission == 5_000

    db_session.add(
        PaymentRefund(
            payment_id=payment.id,
            amount_minor=50_000,
            provider_refund_id=None,
            created_at=datetime(2027, 8, 15, tzinfo=UTC),
        )
    )
    await db_session.commit()
    with time_machine.travel(datetime(2027, 9, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner.id) == 1
        stats = await service.get_stats(partner.id)
    assert stats.statements[0].gross_commission == -5_000
    await db_session.delete(partner)
    await db_session.commit()
    statements = (
        await db_session.scalars(select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner.id))
    ).all()
    allocations = (
        await db_session.scalars(
            select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.payment_id == payment.id)
        )
    ).all()
    assert len(statements) == 2
    assert len(allocations) == 1
    assert allocations[0].customer_workspace_id == customer_id


async def test_a_stamped_payment_cannot_move_to_a_different_partner(db_session):
    partner = await _make_workspace(db_session, "OriginalPartner")
    other = await _make_workspace(db_session, "LaterPartner")
    client = await _make_workspace(db_session, "MovedClient", partner_id=other.id)
    db_session.add(
        Payment(
            workspace_id=client.id,
            partner_workspace_id=partner.id,
            amount=100_000,
            received_amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            paid_at=utcnow(),
        )
    )
    await db_session.commit()

    service = PartnerService(db_session)
    assert (await service.get_stats(partner.id)).accrued[0].gross_commission == 10_000
    assert (await service.get_stats(other.id)).accrued[0].gross_commission == 0


@pytest.mark.parametrize("captured", [False, True])
async def test_explicitly_direct_payment_never_uses_a_later_workspace_referral(db_session, captured):
    partner = await _make_workspace(db_session, "LaterReferral")
    customer = await _make_workspace(db_session, "OriginallyDirect", partner_id=partner.id)
    db_session.add(
        Payment(
            workspace_id=customer.id,
            partner_workspace_id=None,
            amount=100_000,
            received_amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_data={PARTNER_ATTRIBUTION_CAPTURED_KEY: True} if captured else None,
            paid_at=utcnow(),
        )
    )
    await db_session.commit()

    stats = await PartnerService(db_session).get_stats(partner.id)

    assert stats.accrued[0].gross_commission == (0 if captured else 10_000)


@pytest.mark.parametrize("delete_before_close", [False, True])
@pytest.mark.parametrize("currency", [CurrencyEnum.RUB, CurrencyEnum.BYN, CurrencyEnum.KZT])
async def test_partner_deletion_preserves_bonus_tier_and_later_refund(
    db_session,
    monkeypatch,
    delete_before_close,
    currency,
):
    notification = AsyncMock()
    monkeypatch.setattr("src.services.partner.notify_billing_event", notification)
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "ArchivedTerms", currency=currency, enrolled_days_ago=5)
        partner.partner_tier = PartnerTierEnum.INTEGRATOR
        partner.partner_tier_below_since = month_start(datetime(2027, 6, 15, tzinfo=UTC), CONFIG.TIMEZONE)
        client = await _make_workspace(db_session, "ArchivedTermsClient", partner_id=partner.id, currency=currency)
        partner_id = partner.id
        enrolled_at = partner.partner_enrolled_at
        below_since = partner.partner_tier_below_since
        payment = Payment(
            workspace_id=client.id,
            partner_workspace_id=partner_id,
            amount=100_000,
            received_amount=100_000,
            currency=currency,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_transaction_id=f"archived-partner-{uuid4().hex}",
            paid_at=utcnow(),
        )
        db_session.add(payment)
        await db_session.commit()
        if delete_before_close:
            assert await WorkspaceService(db_session).delete_workspace(partner_id)
        service = PartnerService(db_session)
        assert await service.close_prior_month(partner_id) == 0

    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 1
        assert await service.close_prior_month(partner_id) == 0
        statement = (
            await db_session.scalars(
                select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner_id)
            )
        ).one()
        allocation = (
            await db_session.scalars(
                select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.payment_id == payment.id)
            )
        ).one()
        assert (allocation.rate_percent, allocation.commission_minor) == (30, 30_000)
        assert (statement.gross_commission, statement.currency) == (30_000, currency)
        if not delete_before_close:
            assert await WorkspaceService(db_session).delete_workspace(partner_id)
        archive = (
            await db_session.scalars(select(FinancialArchive).where(FinancialArchive.workspace_id == partner_id))
        ).one()
        assert archive.id != partner_id
        assert (archive.partner_enrolled_at, archive.partner_tier, archive.partner_tier_below_since) == (
            enrolled_at,
            PartnerTierEnum.INTEGRATOR,
            below_since,
        )
        assert archive.obligations_resolved_at is None
        await db_session.refresh(client)
        assert client.partner_id is None
        assert await service.get_stats(partner_id) is None
        await service.mark_statement_paid(statement.id, 30_000, "paid-before-refund")
        await resolve_archive_obligations(db_session, partner_id, "paid-before-refund", utcnow())
        await db_session.commit()

    with time_machine.travel(datetime(2027, 8, 15, tzinfo=UTC), tick=False):
        refunded = await PaymentService(db_session).record_refund(
            PaymentProviderEnum.TOCHKA_BUSINESS,
            payment.provider_transaction_id,
            100_000,
            "archived-full-refund",
        )
        assert refunded.refunded_amount == 100_000
    with time_machine.travel(datetime(2027, 9, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 1
        assert await service.close_prior_month(partner_id) == 0
        statements = (
            await db_session.scalars(
                select(PartnerStatement)
                .where(PartnerStatement.partner_workspace_id == partner_id)
                .order_by(PartnerStatement.period_start)
            )
        ).all()
        assert [row.gross_commission for row in statements] == [30_000, -30_000]
        assert statements[-1].paid_amount == 0
        await db_session.refresh(archive)
        assert archive.obligations_resolved_at is None
        assert archive.resolution_reference is None
        await db_session.refresh(allocation)
        assert (allocation.rate_percent, allocation.commission_minor) == (30, 30_000)
    notification.assert_not_awaited()


@pytest.mark.parametrize("customer_deleted", [False, True])
async def test_pending_payment_settled_after_partner_deletion_closes_in_receipt_month(
    db_session,
    test_user,
    create_payment,
    create_subscription,
    monkeypatch,
    customer_deleted,
):
    monkeypatch.setattr("src.services.payment_settlement.on_payment_credited", AsyncMock())
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "PendingPartner", enrolled_days_ago=5)
        partner_id = partner.id
        client = await db_session.get(Workspace, test_user.workspace_id)
        client.partner_id = partner_id
        sub = await create_subscription()
        payment = await create_payment(
            partner_workspace_id=partner_id,
            amount=100_000,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
        )
        await db_session.commit()
        assert await WorkspaceService(db_session).delete_workspace(partner_id)
        archive = (
            await db_session.scalars(select(FinancialArchive).where(FinancialArchive.workspace_id == partner_id))
        ).one()
        assert archive.obligations_resolved_at is None
        with pytest.raises(FinancialObligationsUnresolved):
            await resolve_archive_obligations(db_session, partner_id, "payment-still-pending", utcnow())
        if customer_deleted:
            assert await WorkspaceService(db_session).delete_workspace(client.id)
        else:
            await db_session.refresh(client)
            assert client.partner_id is None

    with time_machine.travel(datetime(2027, 8, 15, tzinfo=UTC), tick=False):
        event = WebhookEvent(
            WebhookEventType.PAYMENT_SUCCEEDED,
            f"after-partner-deletion-{uuid4().hex}",
            100_000,
            "RUB",
            {"payment_id": str(payment.id)},
        )
        await PaymentService(db_session)._handle_payment_succeeded(
            event,
            PaymentProviderEnum.TOCHKA_BUSINESS,
            skip_cross_check=True,
        )
        await db_session.refresh(payment)
        assert payment.partner_workspace_id == partner_id
        assert payment.status == PaymentStatusEnum.SUCCEEDED
        assert payment.paid_at == utcnow()
        if not customer_deleted:
            await db_session.refresh(sub)
            assert sub.credit_balance == 100_000
        service = PartnerService(db_session)
        assert await service.close_prior_month(partner_id) == 0

    with time_machine.travel(datetime(2027, 9, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 1
        assert await service.close_prior_month(partner_id) == 0
        statement = (
            await db_session.scalars(
                select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner_id)
            )
        ).one()
        assert statement.period_start == month_start(payment.paid_at, CONFIG.TIMEZONE)
        assert statement.gross_commission == 20_000


async def test_archived_partner_empty_months_advance_the_existing_tier_protection_clock(db_session):
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "ArchivedProtection")
        partner.partner_tier = PartnerTierEnum.INTEGRATOR
        partner_id = partner.id
        client = await _make_workspace(db_session, "ArchivedProtectionClient", partner_id=partner_id)
        db_session.add(
            Payment(
                workspace_id=client.id,
                partner_workspace_id=partner_id,
                amount=100_000,
                received_amount=100_000,
                currency=CurrencyEnum.RUB,
                status=PaymentStatusEnum.SUCCEEDED,
                payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
                paid_at=utcnow(),
            )
        )
        await db_session.commit()
        assert await WorkspaceService(db_session).delete_workspace(partner_id)
    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 1
    with time_machine.travel(datetime(2027, 9, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 0
        archive = (
            await db_session.scalars(select(FinancialArchive).where(FinancialArchive.workspace_id == partner_id))
        ).one()
        assert archive.partner_tier == PartnerTierEnum.INTEGRATOR
        assert archive.partner_tier_below_since == month_start(datetime(2027, 7, 15, tzinfo=UTC), CONFIG.TIMEZONE)
    with time_machine.travel(datetime(2027, 11, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 0
        await db_session.refresh(archive)
        assert archive.partner_tier == PartnerTierEnum.CONSULTANT
        assert archive.partner_tier_below_since is None


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("late_event", ["payment", "refund"])
async def test_partner_close_progresses_across_more_than_one_batch_of_empty_months(
    db_session,
    monkeypatch,
    archived,
    late_event,
):
    monkeypatch.setattr("src.services.payment_settlement.on_payment_credited", AsyncMock())
    with time_machine.travel(datetime(2027, 7, 15, tzinfo=UTC), tick=False):
        partner = await _make_workspace(db_session, "LongGapPartner", enrolled_days_ago=5)
        partner_id = partner.id
        customer = await _make_workspace(db_session, "LongGapCustomer", partner_id=partner_id)
        original = Payment(
            workspace_id=customer.id,
            partner_workspace_id=partner_id,
            amount=100_000,
            received_amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            provider_transaction_id=f"long-gap-original-{uuid4().hex}",
            paid_at=utcnow(),
        )
        db_session.add(original)
        pending = None
        if late_event == "payment":
            pending = Payment(
                workspace_id=customer.id,
                partner_workspace_id=partner_id,
                amount=200_000,
                currency=CurrencyEnum.RUB,
                status=PaymentStatusEnum.PENDING,
                payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
                provider_data={PARTNER_ATTRIBUTION_CAPTURED_KEY: True},
            )
            db_session.add(pending)
        await db_session.commit()

    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 8, 1, tzinfo=UTC), tick=False):
        assert await service.close_prior_month(partner_id) == 1
        first = (
            await db_session.scalars(
                select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner_id)
            )
        ).one()
        await service.mark_statement_paid(first.id, 20_000, "original-commission-paid")
        first_id = first.id
        first_end = first.period_end
        if archived:
            assert await WorkspaceService(db_session).delete_workspace(partner_id)
            archive = (
                await db_session.scalars(select(FinancialArchive).where(FinancialArchive.workspace_id == partner_id))
            ).one()
            assert archive.partner_closed_through == first_end

    late_start = add_months(first_end, partner_module.MAX_CATCHUP_MONTHS + 2, CONFIG.TIMEZONE)
    target = add_months(late_start, 1, CONFIG.TIMEZONE)
    with time_machine.travel(late_start + timedelta(days=14), tick=False):
        payments = PaymentService(db_session)
        if late_event == "payment":
            await payments.process_payment_webhook(
                WebhookEvent(
                    WebhookEventType.PAYMENT_SUCCEEDED,
                    f"long-gap-receipt-{uuid4().hex}",
                    pending.amount,
                    pending.currency.value,
                    {"payment_id": str(pending.id)},
                ),
                pending.payment_provider,
                skip_cross_check=True,
            )
        else:
            await payments.record_refund(
                original.payment_provider, original.provider_transaction_id, original.amount, "long-gap-full-refund"
            )

    with time_machine.travel(target + timedelta(hours=1), tick=False):
        assert await service.close_prior_month(partner_id) == 0
        assert await service.close_prior_month(partner_id) == 1
        assert await service.close_prior_month(partner_id) == 0

        if archived:
            await db_session.refresh(archive)
            state = archive
        else:
            await db_session.refresh(partner)
            state = partner
        assert state.partner_closed_through == target
        tier_after = (state.partner_tier, state.partner_tier_below_since)
        assert (
            await service._close_one_month(partner_id, first_end, add_months(first_end, 1, CONFIG.TIMEZONE), utcnow())
            == 0
        )
        await db_session.refresh(state)
        assert state.partner_closed_through == target
        assert (state.partner_tier, state.partner_tier_below_since) == tier_after

    statements = (
        await db_session.scalars(
            select(PartnerStatement)
            .where(PartnerStatement.partner_workspace_id == partner_id)
            .order_by(PartnerStatement.period_start)
        )
    ).all()
    assert len(statements) == 2
    assert (statements[0].id, statements[0].gross_commission, statements[0].paid_amount) == (first_id, 20_000, 20_000)
    assert statements[0].status == PartnerStatementStatusEnum.PAID
    assert statements[1].period_start == late_start
    assert statements[1].gross_commission == (20_000 if late_event == "payment" else -20_000)
    assert statements[1].status == (
        PartnerStatementStatusEnum.CONFIRMED if late_event == "payment" else PartnerStatementStatusEnum.PAID
    )
    assert statements[1].paid_amount == (None if late_event == "payment" else 0)
    allocations = (
        await db_session.scalars(
            select(PartnerCommissionAllocation).where(
                PartnerCommissionAllocation.statement_id.in_([s.id for s in statements])
            )
        )
    ).all()
    original_allocation = next(row for row in allocations if row.payment_id == original.id)
    assert (
        original_allocation.basis_minor,
        original_allocation.rate_percent,
        original_allocation.commission_minor,
    ) == (
        100_000,
        20,
        20_000,
    )
    assert len(allocations) == (2 if late_event == "payment" else 1)
    if late_event == "payment":
        later_allocation = next(row for row in allocations if row.payment_id == pending.id)
        assert (later_allocation.basis_minor, later_allocation.rate_percent, later_allocation.commission_minor) == (
            200_000,
            10,
            20_000,
        )
        await db_session.refresh(pending)
        assert (pending.status, pending.received_amount) == (PaymentStatusEnum.SUCCEEDED, 200_000)
    else:
        await db_session.refresh(original)
        assert original.refunded_amount == 100_000


@pytest.mark.parametrize("archived", [False, True])
async def test_concurrent_closes_freeze_one_statement_and_one_allocation(committed_billing_world, archived):
    partner_id = committed_billing_world.workspace_id
    period_start = month_start(utcnow() - timedelta(days=35), CONFIG.TIMEZONE)
    period_end = add_months(period_start, 1, CONFIG.TIMEZONE)
    async with async_session_maker() as session:
        payment = Payment(
            workspace_id=uuid4(),
            partner_workspace_id=partner_id,
            amount=100_000,
            received_amount=100_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.TOCHKA_BUSINESS,
            paid_at=period_start + timedelta(days=5),
        )
        session.add(payment)
        await session.commit()
        payment_id = payment.id
        if archived:
            await WorkspaceService(session).delete_workspace(partner_id)
    barrier = asyncio.Barrier(2)

    async def close():
        async with async_session_maker() as session:
            await barrier.wait()
            return await PartnerService(session)._close_one_month(partner_id, period_start, period_end, utcnow())

    try:
        async with asyncio.timeout(10):
            assert sorted(await asyncio.gather(close(), close())) == [0, 1]
        async with async_session_maker() as session:
            allocations = (
                await session.scalars(
                    select(PartnerCommissionAllocation).where(PartnerCommissionAllocation.payment_id == payment_id)
                )
            ).all()
            statements = (
                await session.scalars(
                    select(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner_id)
                )
            ).all()
            assert len(allocations) == len(statements) == 1
            assert allocations[0].commission_minor == statements[0].gross_commission == 10_000
    finally:
        async with async_session_maker() as session:
            await session.execute(
                delete(PartnerCommissionAllocation).where(PartnerCommissionAllocation.payment_id == payment_id)
            )
            await session.execute(delete(PartnerStatement).where(PartnerStatement.partner_workspace_id == partner_id))
            await session.execute(delete(Payment).where(Payment.id == payment_id))
            await session.commit()


async def test_annual_payment_keeps_the_contractual_30_day_active_mrr_gate(
    db_session,
    test_user,
    create_test_user,
    create_subscription,
    create_payment,
):
    partner = await db_session.get(Workspace, test_user.workspace_id)
    customer = await create_test_user()
    customer_ws = await db_session.get(Workspace, customer.workspace_id)
    customer_ws.partner_id = partner.id
    paid_at = datetime(2027, 1, 15, tzinfo=UTC)
    sub = await create_subscription(
        owner=customer,
        billing_interval=BillingIntervalEnum.YEARLY,
        current_period_start=paid_at,
        current_period_end=datetime(2028, 1, 15, tzinfo=UTC),
    )
    await create_payment(
        owner=customer,
        amount=1_200_000,
        received_amount=1_200_000,
        partner_workspace_id=partner.id,
        billing_interval=BillingIntervalEnum.YEARLY,
        status=PaymentStatusEnum.SUCCEEDED,
        paid_at=paid_at,
    )
    await db_session.commit()

    service = PartnerService(db_session)
    with time_machine.travel(datetime(2027, 2, 1, tzinfo=UTC), tick=False):
        assert (await service.get_stats(partner.id)).accrued[0].active_mrr == 400_000
    with time_machine.travel(datetime(2027, 2, 16, tzinfo=UTC), tick=False):
        assert sub.current_period_end > utcnow()
        assert (await service.get_stats(partner.id)).accrued[0].active_mrr == 0
