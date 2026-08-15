from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.config import CONFIG
from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PaymentStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.partner import PartnerStatementStatusEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, Subscription
from src.models.partner import PartnerStatement
from src.models.workspace import Workspace
from src.models.workspace_membership import WorkspaceMembership
from src.services import partner as partner_module
from src.services.ledger import apply_balance_delta
from src.services.partner import (
    PartnerService,
    _commission,
    _month_floor,
    _next_month_start,
    _qualified_tier,
)
from src.services.payment import PaymentService
from src.services.user import UserService
from src.taskiq.tasks.billing import close_partner_statements_task
from src.utils.time_utils import utcnow


def _prev_month_start(month_start: datetime, tz: str) -> datetime:
    return _month_floor(month_start - timedelta(days=1), tz)


@pytest.mark.parametrize(
    "spend,pct,expected",
    [
        (50_000, 30, 15_000),
        (0, 30, 0),
        (1, 50, 1),  # 0.5 -> round HALF UP -> 1 (banker's rounding would give 0)
        (33_333, 30, 10_000),  # 9999.9 -> 10000
    ],
)
def test_commission_round_half_up(spend, pct, expected):
    assert _commission(spend, pct) == expected
    assert isinstance(_commission(spend, pct), int)


def test_commission_money_invariants():
    for spend in range(0, 100_001, 311):
        for pct in (10, 20, 30, 50):
            c = _commission(spend, pct)
            ref = int((Decimal(spend * pct) / 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            assert c == ref
            assert isinstance(c, int)
            assert 0 <= c <= spend
    assert _commission(1000, 30) <= _commission(1001, 30)  # monotonic in spend


@pytest.mark.parametrize(
    "active_mrr,expected_tier,expected_pct",
    [
        (0, "consultant", 10),
        (99_999_99, "consultant", 10),  # just below 100 000 ₽
        (100_000_00, "integrator", 20),  # exactly 100 000 ₽
        (999_999_99, "integrator", 20),  # just below 1 000 000 ₽
        (1_000_000_00, "strategist", 30),  # exactly 1 000 000 ₽
        (5_000_000_00, "strategist", 30),
    ],
)
def test_qualified_tier(active_mrr, expected_tier, expected_pct):
    tier, pct, _ = _qualified_tier(active_mrr)
    assert tier == expected_tier
    assert pct == expected_pct


def test_qualified_tier_next_threshold():
    assert _qualified_tier(0)[2] == 100_000_00  # consultant -> integrator
    assert _qualified_tier(100_000_00)[2] == 1_000_000_00  # integrator -> strategist
    assert _qualified_tier(1_000_000_00)[2] is None  # top tier


def test_month_floor_uses_local_month_boundary():
    dt = datetime(2026, 7, 31, 22, 0, tzinfo=UTC)
    assert _month_floor(dt, "Europe/Moscow") == datetime(2026, 7, 31, 21, 0, tzinfo=UTC)  # 2026-08-01 00:00 MSK
    assert _month_floor(dt, "UTC") == datetime(2026, 7, 1, 0, 0, tzinfo=UTC)  # the old UTC-month behavior


def test_next_month_start_increments_local_month_not_utc():
    mar_start = _month_floor(datetime(2026, 3, 15, 12, 0, tzinfo=UTC), "Europe/Moscow")
    assert mar_start == datetime(2026, 2, 28, 21, 0, tzinfo=UTC)  # 2026-03-01 00:00 MSK, UTC .month is February
    assert _next_month_start(mar_start, "Europe/Moscow") == datetime(2026, 3, 31, 21, 0, tzinfo=UTC)  # 2026-04-01 MSK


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
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            paid_at=paid_at or utcnow(),
            workspace_id=workspace_id,
        )
    )
    await db.flush()


async def _new_workspace_id(db, user_id):
    return (
        await db.execute(select(WorkspaceMembership.workspace_id).where(WorkspaceMembership.user_id == user_id))
    ).scalar_one()


async def test_get_stats_generates_code_and_enrolls(db_session):
    partner = await _make_workspace(db_session, "PartnerA")
    stats = await PartnerService(db_session).get_stats(partner.id)
    assert stats.referral_code and len(stats.referral_code) == 12
    assert partner.partner_enrolled_at is not None
    # Zero referrals still yields a default block: tier visible, §4.5 bonus countdown ticking from enrollment.
    assert len(stats.accrued) == 1
    default = stats.accrued[0]
    assert default.tier == "consultant"
    assert default.gross_commission == 0
    assert default.customers == []
    assert default.bonus_expires_at is not None  # just enrolled -> window open
    assert stats.statements == []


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
    prior_start = _prev_month_start(_month_floor(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE)
    prior_end = _month_floor(utcnow(), CONFIG.TIMEZONE)
    await _add_payment(db_session, client.id, 50_000, paid_at=prior_start + timedelta(days=2))  # in bonus window
    await _add_payment(db_session, client.id, 50_000, paid_at=prior_start + timedelta(days=20))  # after window
    bonus_window = (prior_start, prior_start + timedelta(days=10))
    period = await svc._compute_period(partner.id, prior_start, prior_end, as_of=prior_end, bonus_window=bonus_window)
    c = period[0].customers[0]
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


async def test_tier_crossing_to_integrator_in_accrued(db_session):
    partner = await _make_workspace(db_session, "PartnerTier", enrolled_days_ago=200)
    big = await _make_workspace(db_session, "BigCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    await _add_payment(db_session, big.id, 300_000_00)  # active MRR = 300k₽/3 = 100 000 ₽ -> integrator
    acc = (await PartnerService(db_session).get_stats(partner.id)).accrued[0]
    assert acc.tier == "integrator"
    assert acc.base_share == 0.20


async def test_month_boundary_splits_periods(db_session):
    partner = await _make_workspace(db_session, "PartnerBound", enrolled_days_ago=200)
    co = await _make_workspace(db_session, "BoundCo", partner_id=partner.id, created_at=utcnow() - timedelta(days=200))
    cur = _month_floor(utcnow(), CONFIG.TIMEZONE)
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
    prior_payment_date = _prev_month_start(_month_floor(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=5)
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
        paid_at=_prev_month_start(_month_floor(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE),
    )
    stats = await PartnerService(db_session).get_stats(partner.id)
    assert stats.statements == []  # prior month has commission, but only the close task may freeze it


async def test_close_partner_statements_task_covers_all_partners(db_session):
    prior_date = _prev_month_start(_month_floor(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3)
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


async def test_close_partner_statements_task_one_failure_does_not_stop_others(db_session, monkeypatch):
    prior_date = _prev_month_start(_month_floor(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3)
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

    async def _poisoned_close(self, partner_workspace_id, now=None):
        if partner_workspace_id == poisoned_id:
            raise RuntimeError("boom")
        return await real_close(self, partner_workspace_id, now=now)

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
    cur = _month_floor(utcnow(), CONFIG.TIMEZONE)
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
        paid_at=_prev_month_start(_month_floor(utcnow(), CONFIG.TIMEZONE), CONFIG.TIMEZONE) + timedelta(days=3),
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
            payment_provider=PaymentProviderEnum.BANK_TRANSFER,
            provider_transaction_id="txn-refund-1",
            paid_at=utcnow(),
            workspace_id=co.id,
        )
    )
    await db_session.flush()
    svc = PaymentService(db_session)
    p = await svc.record_refund("txn-refund-1", 30_000)
    assert p.refunded_amount == 30_000 and p.refunded_at is not None
    p = await svc.record_refund("txn-refund-1", 999_999)  # cumulative caps at the original amount
    assert p.refunded_amount == 100_000
    assert await svc.record_refund("txn-missing", 1_000) is None  # unknown txn
    with pytest.raises(ValueError, match="refunded_amount_must_be_positive"):
        await svc.record_refund("txn-refund-1", 0)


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
    await svc.record_refund("txn-topup-clawback", 100_000)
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
    await apply_balance_delta(db_session, sub, 30_000, BalanceReasonEnum.TOPUP)
    await apply_balance_delta(db_session, sub, 20_000, BalanceReasonEnum.PLAN_CHANGE_CREDIT)
    db_session.add(
        Payment(
            amount=30_000,
            currency=CurrencyEnum.RUB,
            status=PaymentStatusEnum.SUCCEEDED,
            payment_provider=PaymentProviderEnum.CLOUDPAYMENTS,
            provider_transaction_id="txn-plan-refund",
            paid_at=utcnow(),
            workspace_id=test_user.workspace_id,
            plan_id=test_billing_plan.id,
        )
    )
    await db_session.flush()
    svc = PaymentService(db_session)
    await svc.record_refund("txn-plan-refund", 30_000)
    sub = (
        await db_session.execute(select(Subscription).where(Subscription.workspace_id == test_user.workspace_id))
    ).scalar_one()
    assert sub.credit_balance == 30_000
