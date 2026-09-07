from dataclasses import dataclass
from datetime import datetime
from html import escape

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import CONFIG
from src.enums.billing import PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.telephony import BILLABLE_RENTED_SOURCES, PhoneNumberStatusEnum
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, PaymentReceipt, Subscription
from src.models.financial_archive import FinancialArchive
from src.models.phone_number import PhoneNumber
from src.models.workspace import Workspace
from src.services.billing_invariants import billing_violations
from src.services.partner_tier import month_start
from src.services.payment_lifetime import UNKNOWN_OUTCOME_KEY, pending_can_still_settle
from src.services.subscription_state import RETRY_DELAYS_DAYS, TERMINATION_FLOOR
from src.utils.currency import format_amount

ROW_LIMIT = 20


@dataclass(frozen=True)
class ReviewSection:
    key: str
    title: str
    total: int
    rows: list[str]


@dataclass(frozen=True)
class FinancialReview:
    sections: list[ReviewSection]

    @property
    def open_items(self) -> int:
        return sum(section.total for section in self.sections)


def _payment_row(payment: Payment) -> str:
    data = payment.provider_data or {}
    note = data.get("error") or data.get("reconcile_reason") or data.get(UNKNOWN_OUTCOME_KEY) or "—"
    return (
        f"{payment.id} · workspace {payment.workspace_id} · {format_amount(payment.amount, payment.currency)} · "
        f"{payment.status.value} · {payment.payment_provider.value} · {note}"
    )


async def _section(db: AsyncSession, key: str, title: str, query, row) -> ReviewSection:
    total = (await db.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    rows = [row(item) for item in (await db.execute(query.limit(ROW_LIMIT))).scalars().all()]
    return ReviewSection(key, title, int(total), rows)


async def collect_financial_review(db: AsyncSession, now: datetime) -> FinancialReview:
    sections: list[ReviewSection] = []

    sections.append(
        await _section(
            db,
            "payments_review",
            "Платежи, требующие сверки",
            select(Payment).where(Payment.reconciliation_required.is_(True)).order_by(Payment.updated_at.desc()),
            _payment_row,
        )
    )
    sections.append(
        await _section(
            db,
            "receipts_unresolved",
            "Банковские поступления без решения",
            select(PaymentReceipt).where(PaymentReceipt.resolved_at.is_(None)).order_by(PaymentReceipt.created_at),
            lambda receipt: (
                f"{receipt.provider_receipt_id} · payment {receipt.payment_id} · "
                f"{format_amount(receipt.amount_minor, receipt.currency)} (учтено {receipt.recognized_minor})"
            ),
        )
    )
    sections.append(
        await _section(
            db,
            "charges_unknown",
            "Списания с неизвестным исходом",
            select(Payment)
            .where(
                Payment.status == PaymentStatusEnum.PENDING,
                Payment.provider_data[UNKNOWN_OUTCOME_KEY].astext.is_not(None),
            )
            .order_by(Payment.created_at),
            _payment_row,
        )
    )
    sections.append(
        await _section(
            db,
            "pending_expired",
            "Ожидающие платежи за пределами срока расчёта",
            select(Payment)
            .where(Payment.status == PaymentStatusEnum.PENDING, ~pending_can_still_settle(now))
            .order_by(Payment.created_at),
            _payment_row,
        )
    )
    sections.append(
        await _section(
            db,
            "subscriptions_parked",
            "Подписки, ожидающие вмешательства",
            select(Subscription)
            .where(
                Subscription.status == SubscriptionStatusEnum.PAST_DUE,
                or_(Subscription.next_retry_at.is_(None), Subscription.retry_count > len(RETRY_DELAYS_DAYS)),
            )
            .order_by(Subscription.status_changed_at),
            lambda sub: (
                f"{sub.id} · workspace {sub.workspace_id} · {sub.status_reason or '—'} · "
                f"попыток провайдера {sub.retry_count}, напоминаний {sub.dunning_attempts} · "
                f"следующая попытка {sub.next_retry_at.isoformat() if sub.next_retry_at else 'не назначена'}"
            ),
        )
    )

    sections.append(
        await _section(
            db,
            "subscriptions_suspended",
            "Подписки в периоде приостановки (до завершения по оферте 14.3)",
            select(Subscription)
            .where(Subscription.access_suspended_at.is_not(None))
            .order_by(Subscription.access_suspended_at),
            lambda sub: (
                f"{sub.id} · workspace {sub.workspace_id} · приостановлена {sub.access_suspended_at.date().isoformat()} · "
                f"завершение {(sub.access_suspended_at + TERMINATION_FLOOR).date().isoformat()}"
            ),
        )
    )

    violations: list[str] = []
    workspace_ids = list((await db.execute(select(Subscription.workspace_id).distinct())).scalars())
    for workspace_id in workspace_ids:
        violations.extend(
            f"workspace {workspace_id} · {violation.invariant} · {violation.detail}"
            for violation in await billing_violations(db, workspace_id)
        )
    sections.append(
        ReviewSection("invariants", "Нарушения инвариантов биллинга", len(violations), violations[:ROW_LIMIT])
    )

    ledger = (
        select(
            BalanceEntry.subscription_id.label("subscription_id"),
            func.sum(BalanceEntry.delta_minor).label("ledger_balance"),
            func.sum(BalanceEntry.shortfall_minor).label("shortfall"),
        )
        .group_by(BalanceEntry.subscription_id)
        .subquery()
    )
    wallets = (
        await db.execute(
            select(
                Subscription.workspace_id,
                Subscription.credit_balance,
                ledger.c.ledger_balance,
                ledger.c.shortfall,
            ).outerjoin(ledger, ledger.c.subscription_id == Subscription.id)
        )
    ).all()
    drifted = [
        f"workspace {row.workspace_id} · кошелёк {row.credit_balance} ≠ реестр {int(row.ledger_balance or 0)}"
        for row in wallets
        if row.credit_balance != int(row.ledger_balance or 0)
    ]
    owed = [
        f"workspace {row.workspace_id} · непокрытые списания {int(row.shortfall)}" for row in wallets if row.shortfall
    ]
    sections.append(
        ReviewSection(
            "wallets",
            "Кошельки: расхождения и непокрытые списания",
            len(drifted) + len(owed),
            (drifted + owed)[:ROW_LIMIT],
        )
    )

    sections.append(
        await _section(
            db,
            "archives_open",
            "Финансовые архивы с незакрытыми обязательствами",
            select(FinancialArchive)
            .where(FinancialArchive.obligations_resolved_at.is_(None))
            .order_by(FinancialArchive.closed_at),
            lambda archive: (
                f"workspace {archive.workspace_id} · закрыт {archive.closed_at.date().isoformat()} · "
                f"кошелёк {format_amount(archive.wallet_balance_minor, archive.currency)} · "
                f"{archive.legal_name or '—'} · {archive.contact_email or '—'}"
            ),
        )
    )
    sections.append(
        await _section(
            db,
            "phones_suspended",
            "Приостановленные номера",
            select(PhoneNumber)
            .where(
                PhoneNumber.status == PhoneNumberStatusEnum.SUSPENDED, PhoneNumber.source.in_(BILLABLE_RENTED_SOURCES)
            )
            .order_by(PhoneNumber.suspended_until),
            lambda phone: (
                f"{phone.phone_number} · workspace {phone.workspace_id} · {phone.monthly_fee_minor} в месяц · "
                f"отключение {phone.suspended_until.date().isoformat() if phone.suspended_until else '—'}"
            ),
        )
    )
    pooled = (
        await db.execute(
            select(func.count()).select_from(PhoneNumber).where(PhoneNumber.status == PhoneNumberStatusEnum.POOLED)
        )
    ).scalar_one()
    sections.append(ReviewSection("phones_pooled", "Номера в пуле (аренда у оператора продолжается)", int(pooled), []))

    closed_month = month_start(now, CONFIG.TIMEZONE)
    paid_before_month = exists().where(
        or_(Payment.partner_workspace_id == Workspace.id, Payment.workspace_id == Workspace.id),
        Payment.status == PaymentStatusEnum.SUCCEEDED,
        Payment.paid_at < closed_month,
    )
    sections.append(
        await _section(
            db,
            "partners_stalled",
            "Партнёры с незакрытым прошлым месяцем",
            select(Workspace)
            .where(
                Workspace.partner_enrolled_at.is_not(None),
                or_(Workspace.partner_closed_through.is_(None), Workspace.partner_closed_through < closed_month),
                paid_before_month,
            )
            .order_by(Workspace.partner_enrolled_at)
            .execution_options(cross_workspace=True),
            lambda workspace: (
                f"partner {workspace.id} · закрыто по "
                f"{workspace.partner_closed_through.date().isoformat() if workspace.partner_closed_through else '—'}"
            ),
        )
    )

    return FinancialReview([section for section in sections if section.total])


def render_financial_review(review: FinancialReview, now: datetime) -> tuple[str, str]:
    blocks = []
    for section in review.sections:
        items = "".join(f"<li>{escape(row)}</li>" for row in section.rows)
        hidden = section.total - len(section.rows)
        more = f"<p>… и ещё {hidden}</p>" if hidden > 0 else ""
        blocks.append(f"<h3>{escape(section.title)} — {section.total}</h3><ul>{items}</ul>{more}")
    html = (
        f"<p>Ежедневная финансовая сверка на {escape(now.strftime('%d.%m.%Y %H:%M UTC'))}: "
        f"{review.open_items} позиций требуют внимания.</p>"
        + "".join(blocks)
        + "<p>Порядок разбора — legal/financial-retention-runbook.md и legal/wire-refund-runbook.md.</p>"
    )
    return f"[аллоя ops] 💰 Финансовая сверка: {review.open_items} позиций", html
