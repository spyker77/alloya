import hashlib
import hmac
import random
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx2
import orjson
import time_machine
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from src.enums.billing import BalanceReasonEnum, PaymentProviderEnum, PaymentStatusEnum, SubscriptionStatusEnum
from src.enums.common import CurrencyEnum
from src.enums.telephony import CallDirectionEnum, CallStatusEnum
from src.infrastructure.payments.cloudpayments import CloudPaymentsProvider
from src.models.balance_entry import BalanceEntry
from src.models.billing import Payment, Subscription
from src.models.call import Call
from src.services.billing import CallUsage, capture_call_billing, resolve_entitlement, settle_call_usage
from src.services.billing_invariants import billing_violations
from src.services.dial_errors import BillingNotAllowed
from src.services.ledger import SHORTFALL_RECOVERING_REASONS, ledger_balance, outstanding_shortfall
from src.services.payment import PaymentService
from src.services.payment_errors import PaymentRequestError
from src.services.payment_receipts import received_amount
from src.services.subscription_renewal import process_subscription_renewal
from src.taskiq.tasks.billing import (
    check_subscription_renewals_task,
    process_subscription_renewal_task,
    reconcile_pending_payments_task,
    retry_past_due_subscriptions_task,
)
from src.taskiq.tasks.notification import dispatch_notification_task

SECRET = "money-simulation-secret"
START = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
OK_URL = "https://app.alloya.ru/ok"
FAIL_URL = "https://app.alloya.ru/fail"
PLAN_SPECS = (
    ("sim-start", 99_000, 20, 900),
    ("sim-grow", 299_000, 90, 700),
    ("sim-scale", 990_000, 400, 500),
)
TOPUP_AMOUNTS = (10_000, 50_000, 150_000, 500_000)
TOPUP_WEIGHTS = (0, 2, 8)
CALL_SECONDS = (15, 45, 90, 240, 600, 1_500)
CARD_PERSONAS = (
    ("approve",) * 19 + ("unknown",),
    ("approve",) * 6 + ("decline",) * 3 + ("unknown",),
    ("approve",) * 2 + ("decline",) * 7 + ("unknown",),
)
UNKNOWN_TRUTHS = ("Completed", "Declined")
CARD_PROVIDER_SITES = (
    "src.services.payment_purchase.create_card_provider",
    "src.services.subscription_renewal.create_card_provider",
    "src.services.payment.create_card_provider",
    "src.services.payment_reconciler.create_payment_provider",
    "src.api.payment_webhook.create_payment_provider",
)
CUSTOMER_OPS = (
    ("call", 30),
    ("topup", 8),
    ("refund", 3),
    ("change_plan", 3),
    ("cancel", 1),
    ("resume", 1),
    ("cancel_scheduled", 1),
    ("spend_cap", 1),
    ("replay_webhook", 3),
    ("idle", 20),
)


@dataclass(frozen=True)
class Violation:
    seed: int
    day: int
    step: int
    workspace: int
    invariant: str
    detail: str


@dataclass
class Outcome:
    tape: list[dict]
    violations: list[Violation]


@dataclass
class Workspace:
    index: int
    workspace_id: UUID
    email: str
    transactions: list[tuple[str, int]]
    refund_ids: list[str]
    deferred_calls: list[tuple[int, UUID, int]]
    last_webhook: bytes | None


class FakeCard:
    def __init__(self, seed: int, accounts: dict[str, int]) -> None:
        self.rngs = {account: random.Random(seed * 7919 + index) for account, index in accounts.items()}
        self.namespace = uuid4().int % 10**12
        self.orders = 0
        self.transactions = 0
        self.outcomes: dict[str, str] = {}
        self.charges = 0
        self.truths: dict[str, dict] = {}

    def next_transaction(self) -> int:
        self.transactions += 1
        return self.namespace * 10**4 + self.transactions

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        body = orjson.loads(request.content) if request.content else {}
        path = request.url.path
        if path == "/orders/create":
            self.orders += 1
            order = f"sim-order-{self.namespace}-{self.orders}"
            return httpx2.Response(
                200, json={"Success": True, "Model": {"Id": order, "Url": f"https://pay.invalid/{order}"}}
            )
        if path == "/payments/tokens/charge":
            self.charges += 1
            outcome = self.outcomes.get(str(body.get("AccountId")), "approve")
            transaction = self.next_transaction()
            model = {
                "TransactionId": transaction,
                "Amount": body.get("Amount"),
                "Currency": body.get("Currency", "RUB"),
                "InvoiceId": body.get("InvoiceId"),
                "AccountId": body.get("AccountId"),
            }
            if outcome == "unknown":
                truth = self.rngs[str(body.get("AccountId"))].choice(UNKNOWN_TRUTHS)
                self.truths[str(body.get("InvoiceId"))] = {**model, "Status": truth}
                raise httpx2.ConnectError("simulated network failure")
            if outcome == "vanished":
                raise httpx2.ConnectError("simulated network failure the bank never saw")
            status = "Completed" if outcome == "approve" else "Declined"
            self.truths[str(body.get("InvoiceId"))] = {**model, "Status": status}
            return httpx2.Response(
                200,
                json={
                    "Success": outcome == "approve",
                    "Model": {**model, "Status": status, "CardHolderMessage": "Недостаточно средств"},
                },
            )
        if path == "/payments/find":
            truth = self.truths.get(str(body.get("InvoiceId")))
            if truth is None:
                return httpx2.Response(200, json={"Success": False, "Message": "Not found"})
            return httpx2.Response(200, json={"Success": True, "Model": truth})
        return httpx2.Response(404, json={"Success": False, "Message": f"unexpected path {path}"})

    def provider(self, kind: PaymentProviderEnum) -> CloudPaymentsProvider:
        return CloudPaymentsProvider(transport=httpx2.MockTransport(self.handler))


def signed(body: bytes) -> dict[str, str]:
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).digest()
    return {"Content-HMAC": b64encode(digest).decode(), "Content-Type": "application/json"}


def pay_notification(payment_id: UUID, transaction: int, amount: int, workspace_id: UUID, token: str | None) -> bytes:
    body = {
        "TransactionId": transaction,
        "Amount": amount / 100,
        "Currency": "RUB",
        "InvoiceId": str(payment_id),
        "AccountId": str(workspace_id),
        "Status": "Completed",
        "CardLastFour": "4242",
        "CardType": "MIR",
        "CardExpDate": "12/30",
    }
    if token is not None:
        body["Token"] = token
    return orjson.dumps(body)


async def subscription_of(db, workspace_id: UUID) -> Subscription | None:
    return (
        (
            await db.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan), joinedload(Subscription.previous_plan))
                .where(Subscription.workspace_id == workspace_id)
            )
        )
        .unique()
        .scalar_one_or_none()
    )


async def money_violations(db, workspace_id: UUID) -> list[tuple[str, str]]:
    db.expire_all()
    found: list[tuple[str, str]] = []
    subscriptions = (
        (
            await db.execute(
                select(Subscription)
                .options(joinedload(Subscription.plan), joinedload(Subscription.previous_plan))
                .where(Subscription.workspace_id == workspace_id)
            )
        )
        .unique()
        .scalars()
        .all()
    )
    entries = (await db.execute(select(BalanceEntry).where(BalanceEntry.workspace_id == workspace_id))).scalars().all()
    for subscription in subscriptions:
        ledger = await ledger_balance(db, subscription.id)
        if subscription.credit_balance != ledger:
            found.append(("wallet_is_its_ledger", f"wallet {subscription.credit_balance} ledger {ledger}"))
        owed = await outstanding_shortfall(db, subscription.id)
        if owed < 0:
            found.append(("shortfall_never_over_recovered", f"outstanding {owed}"))
        if subscription.credit_balance < 0:
            found.append(("wallet_never_negative", f"wallet {subscription.credit_balance}"))
        if subscription.status == SubscriptionStatusEnum.CANCELLED:
            entitlement = await resolve_entitlement(subscription)
            if entitlement.admits:
                found.append(("cancelled_admits_no_calls", entitlement.reason))
    orphaned = [entry for entry in entries if entry.subscription_id not in {s.id for s in subscriptions}]
    if orphaned:
        found.append(("ledger_has_an_owner", f"{len(orphaned)} entries without a subscription"))
    found.extend(
        ("entry_is_well_formed", f"{entry.reason} {entry.delta_minor} short {entry.shortfall_minor}")
        for entry in entries
        if entry.balance_after < 0
        or (entry.shortfall_minor > 0 and entry.delta_minor > 0)
        or (entry.shortfall_minor < 0 and entry.reason not in SHORTFALL_RECOVERING_REASONS)
    )
    found.extend(
        (f"spec:{violation.invariant}", violation.detail) for violation in await billing_violations(db, workspace_id)
    )
    by_payment: dict[str, dict[str, int]] = {}
    for entry in entries:
        payment_id = (entry.detail or {}).get("payment_id")
        if payment_id is None:
            continue
        key = entry.reason.value
        if entry.reason == BalanceReasonEnum.REFUND_CLAWBACK:
            key = f"clawback:{(entry.detail or {}).get('scope')}"
            amount = -entry.delta_minor + entry.shortfall_minor
        else:
            amount = entry.delta_minor - min(entry.shortfall_minor, 0)
        sums = by_payment.setdefault(payment_id, {})
        sums[key] = sums.get(key, 0) + amount
    payments = (await db.execute(select(Payment).where(Payment.workspace_id == workspace_id))).scalars().all()
    for payment in payments:
        sums = by_payment.get(str(payment.id), {})
        cash = received_amount(payment) if payment.status == PaymentStatusEnum.SUCCEEDED else 0
        credited = sums.get(BalanceReasonEnum.TOPUP.value, 0)
        if credited != payment.wallet_credit_minor:
            found.append(
                ("topup_is_the_credited_cash", f"{payment.id} ledger {credited} payment {payment.wallet_credit_minor}")
            )
        if payment.wallet_credit_minor > cash:
            found.append(("credit_is_backed_by_cash", f"{payment.id} credit {payment.wallet_credit_minor} cash {cash}"))
        if payment.status == PaymentStatusEnum.SUCCEEDED and payment.refunded_amount > cash:
            found.append(("refund_within_receipt", f"{payment.id} refunded {payment.refunded_amount} cash {cash}"))
        spendable = credited - sums.get("clawback:topup", 0)
        if payment.status == PaymentStatusEnum.SUCCEEDED and spendable > cash - payment.refunded_amount:
            found.append(
                (
                    "refunded_cash_is_not_spendable",
                    f"{payment.id} credited {credited} clawed {sums.get('clawback:topup', 0)} "
                    f"cash {cash} refunded {payment.refunded_amount}",
                )
            )
        reserved = -sums.get(BalanceReasonEnum.RENEWAL_CHARGE.value, 0)
        released = sums.get(BalanceReasonEnum.RENEWAL_CHARGE_REFUND.value, 0)
        if released > reserved:
            found.append(("reserve_released_once", f"{payment.id} reserved {reserved} released {released}"))
        charged = -sums.get(BalanceReasonEnum.PLAN_CHANGE_CHARGE.value, 0)
        returned = sums.get(BalanceReasonEnum.PLAN_CHANGE_REFUND.value, 0)
        if returned > charged:
            found.append(("upgrade_returned_once", f"{payment.id} charged {charged} returned {returned}"))
    return found


async def state_fingerprint(db, workspace_id: UUID) -> tuple:
    db.expire_all()
    subscription = await subscription_of(db, workspace_id)
    payments = (
        await db.execute(
            select(
                Payment.id,
                Payment.status,
                Payment.received_amount,
                Payment.refunded_amount,
                Payment.wallet_credit_minor,
            )
            .where(Payment.workspace_id == workspace_id)
            .order_by(Payment.id)
        )
    ).all()
    entries = (
        await db.execute(
            select(BalanceEntry.id).where(BalanceEntry.workspace_id == workspace_id).order_by(BalanceEntry.id)
        )
    ).all()
    wallet = None
    if subscription is not None:
        wallet = (
            subscription.status,
            subscription.credit_balance,
            subscription.current_period_end,
            subscription.plan_id,
        )
    return wallet, tuple(tuple(row) for row in payments), tuple(row[0] for row in entries)


class MoneyWorld:
    def __init__(self, seed: int, db, client, plans: list, workspaces: list[Workspace], clock) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.db = db
        self.client = client
        self.plans = [
            (plan.id, label, plan.monthly_price) for plan, (label, _, _, _) in zip(plans, PLAN_SPECS, strict=True)
        ]
        self.workspaces = workspaces
        self.clock = clock
        self.card = FakeCard(seed, {str(workspace.workspace_id): workspace.index for workspace in workspaces})
        self.tape: list[dict] = []
        self.violations: list[Violation] = []
        self.day = 0
        self.refunds = 0
        self.personas = {workspace.index: self.rng.choice(CARD_PERSONAS) for workspace in workspaces}
        self.topup_weights = {workspace.index: self.rng.choice(TOPUP_WEIGHTS) for workspace in workspaces}

    def service(self) -> PaymentService:
        return PaymentService(self.db)

    def at(self, day: int, minutes: int) -> None:
        self.day = day
        self.clock.move_to(START + timedelta(days=day, minutes=minutes))

    async def deliver(self, workspace: Workspace, body: bytes) -> int:
        response = await self.client.post("/webhook/payment/cloudpayments", content=body, headers=signed(body))
        workspace.last_webhook = body
        return response.status_code

    async def settle_checkout(self, workspace: Workspace, payment_id: UUID, amount: int, token: str | None) -> str:
        transaction = self.card.next_transaction()
        status = await self.deliver(
            workspace,
            pay_notification(payment_id, transaction, amount, workspace.workspace_id, token),
        )
        if status != 200:
            return f"webhook_status_{status}"
        workspace.transactions.append((str(transaction), amount))
        return "paid"

    async def subscribe(self, workspace: Workspace, plan_index: int) -> str:
        plan_id, label, price = self.plans[plan_index]
        try:
            checkout = await self.service().create_checkout(
                workspace.workspace_id,
                plan_id,
                PaymentProviderEnum.CLOUDPAYMENTS,
                workspace.email,
                OK_URL,
                FAIL_URL,
            )
        except PaymentRequestError as error:
            return f"refused:{type(error).__name__}"
        outcome = await self.settle_checkout(workspace, checkout.payment_id, price, f"tok-{workspace.index}")
        return f"subscribe:{label}:{outcome}"

    async def topup(self, workspace: Workspace, amount: int) -> str:
        try:
            checkout = await self.service().create_topup(
                workspace.workspace_id,
                amount,
                PaymentProviderEnum.CLOUDPAYMENTS,
                workspace.email,
                OK_URL,
                FAIL_URL,
            )
        except PaymentRequestError as error:
            return f"refused:{type(error).__name__}"
        return f"topup:{amount}:{await self.settle_checkout(workspace, checkout.payment_id, amount, None)}"

    async def call(self, workspace: Workspace, seconds: int, settle_after_days: int) -> str:
        call = Call(
            direction=CallDirectionEnum.INCOMING,
            called_number="+74950000000",
            outgoing_number=f"+7916000{workspace.index:04d}",
            status=CallStatusEnum.PROCESSING,
            workspace_id=workspace.workspace_id,
            currency=CurrencyEnum.RUB,
            duration=seconds,
        )
        self.db.add(call)
        await self.db.flush()
        try:
            await capture_call_billing(self.db, call)
        except BillingNotAllowed as error:
            await self.db.rollback()
            return f"refused:{error.reason}"
        await self.db.commit()
        if settle_after_days > 0:
            workspace.deferred_calls.append((self.day + settle_after_days, call.id, seconds))
            return f"call:{seconds}:deferred"
        charged = await settle_call_usage(CallUsage(workspace.workspace_id, call.id, seconds))
        return f"call:{seconds}:charged:{charged}"

    async def settle_deferred(self, workspace: Workspace) -> list[str]:
        due = [entry for entry in workspace.deferred_calls if entry[0] <= self.day]
        workspace.deferred_calls = [entry for entry in workspace.deferred_calls if entry[0] > self.day]
        outcomes = []
        for _, call_id, seconds in due:
            charged = await settle_call_usage(CallUsage(workspace.workspace_id, call_id, seconds))
            outcomes.append(f"late_call:{seconds}:charged:{charged}")
        return outcomes

    async def refund(self, workspace: Workspace, transaction_index: int, share: float, refund_id: str) -> str:
        transaction, amount = workspace.transactions[transaction_index]
        refunded = max(1, int(amount * share))
        payment = await self.service().record_refund(
            PaymentProviderEnum.CLOUDPAYMENTS,
            transaction,
            refunded,
            refund_id,
        )
        return f"refund:{refunded}:{'recorded' if payment is not None else 'unknown_payment'}"

    async def change_plan(self, workspace: Workspace, plan_index: int) -> str:
        plan_id, label, _ = self.plans[plan_index]
        try:
            response = await self.service().change_plan(workspace.workspace_id, plan_id)
        except PaymentRequestError as error:
            return f"refused:{type(error).__name__}"
        return f"change_plan:{label}:charged:{response.amount_charged}"

    async def cancel(self, workspace: Workspace) -> str:
        try:
            result = await self.service().cancel_subscription(workspace.workspace_id)
        except PaymentRequestError as error:
            return f"refused:{type(error).__name__}"
        return "cancel:none" if result is None else f"cancel:{result.status.value}"

    async def resume(self, workspace: Workspace) -> str:
        try:
            result = await self.service().resume_subscription(workspace.workspace_id)
        except PaymentRequestError as error:
            return f"refused:{type(error).__name__}"
        return "resume:none" if result is None else f"resume:{result.status.value}"

    async def cancel_scheduled(self, workspace: Workspace) -> str:
        try:
            result = await self.service().cancel_scheduled_plan_change(workspace.workspace_id)
        except PaymentRequestError as error:
            return f"refused:{type(error).__name__}"
        return "cancel_scheduled:none" if result is None else "cancel_scheduled:done"

    async def spend_cap(self, workspace: Workspace, cap: int | None) -> str:
        result = await self.service().set_spend_cap(workspace.workspace_id, cap)
        return f"spend_cap:{cap}:{'set' if result is not None else 'none'}"

    async def replay_webhook(self, workspace: Workspace) -> str:
        if workspace.last_webhook is None:
            return "replay:nothing"
        before = await state_fingerprint(self.db, workspace.workspace_id)
        status = await self.deliver(workspace, workspace.last_webhook)
        after = await state_fingerprint(self.db, workspace.workspace_id)
        if before != after:
            self.flag(workspace, "replayed_webhook_changes_nothing", "state changed on replay")
        return f"replay:{status}"

    async def billing_night(self) -> None:
        self.clock.move_to(START + timedelta(days=self.day, hours=-6))

        owners = {
            str(subscription.id): workspace
            for workspace in self.workspaces
            if (subscription := await subscription_of(self.db, workspace.workspace_id)) is not None
        }

        async def inline_renewal(subscription_id: str) -> None:
            result = await process_subscription_renewal(subscription_id)
            owner = owners.get(subscription_id)
            if owner is not None:
                self.record(owner, "renewal", f"renewal:{result.get('status')}:{result.get('reason', '')}")

        with patch.object(process_subscription_renewal_task, "kiq", side_effect=inline_renewal):
            renewals = await check_subscription_renewals_task()
            self.clock.move_to(START + timedelta(days=self.day, hours=-5, minutes=-30))
            retries = await retry_past_due_subscriptions_task()
        self.record(None, "night", f"renewals:{renewals.get('enqueued')}:retries:{retries.get('enqueued')}")
        self.clock.move_to(START + timedelta(days=self.day, hours=3))
        reconciled = await reconcile_pending_payments_task()
        counted = {key: value for key, value in sorted(reconciled.items()) if isinstance(value, int) and value}
        self.record(None, "reconcile_pending", str(counted))
        for workspace in self.workspaces:
            for outcome in await self.settle_deferred(workspace):
                self.record(workspace, "late_call", outcome)
            await self.check(workspace)

    def flag(self, workspace: Workspace, invariant: str, detail: str) -> None:
        self.violations.append(Violation(self.seed, self.day, len(self.tape), workspace.index, invariant, detail))

    async def check(self, workspace: Workspace) -> None:
        known = {(v.workspace, v.invariant, v.detail) for v in self.violations}
        for invariant, detail in await money_violations(self.db, workspace.workspace_id):
            if (workspace.index, invariant, detail) not in known:
                self.flag(workspace, invariant, detail)

    def record(self, workspace: Workspace | None, op: str, outcome: str) -> None:
        self.tape.append(
            {
                "day": self.day,
                "step": len(self.tape),
                "workspace": workspace.index if workspace is not None else None,
                "op": op,
                "outcome": outcome,
            }
        )

    async def act(self, workspace: Workspace, op: str, outcome) -> None:
        self.record(workspace, op, await outcome)
        await self.check(workspace)

    async def random_turn(self, workspace: Workspace) -> None:
        subscription = await subscription_of(self.db, workspace.workspace_id)
        if subscription is None or subscription.status in (
            SubscriptionStatusEnum.TRIALING,
            SubscriptionStatusEnum.CANCELLED,
        ):
            if self.rng.random() < 0.5:
                await self.act(workspace, "subscribe", self.subscribe(workspace, self.rng.randrange(len(self.plans))))
            return
        names = [name for name, _ in CUSTOMER_OPS]
        weights = [self.topup_weights[workspace.index] if name == "topup" else weight for name, weight in CUSTOMER_OPS]
        op = self.rng.choices(names, weights)[0]
        if op == "call":
            settle_after = self.rng.choice((0, 0, 0, 0, 1, 2, 5))
            await self.act(workspace, op, self.call(workspace, self.rng.choice(CALL_SECONDS), settle_after))
        elif op == "topup":
            await self.act(workspace, op, self.topup(workspace, self.rng.choice(TOPUP_AMOUNTS)))
        elif op == "refund" and workspace.transactions:
            if workspace.refund_ids and self.rng.random() < 0.2:
                refund_id = self.rng.choice(workspace.refund_ids)
            else:
                self.refunds += 1
                refund_id = f"sim-refund-{self.seed}-{self.refunds}"
                workspace.refund_ids.append(refund_id)
            index = self.rng.randrange(len(workspace.transactions))
            share = self.rng.choice((1.0, 1.0, 0.5, 0.1))
            await self.act(workspace, op, self.refund(workspace, index, share, refund_id))
        elif op == "change_plan":
            await self.act(workspace, op, self.change_plan(workspace, self.rng.randrange(len(self.plans))))
        elif op == "spend_cap":
            await self.act(workspace, op, self.spend_cap(workspace, self.rng.choice((None, 50_000, 500_000))))
        elif op in ("cancel", "resume", "cancel_scheduled", "replay_webhook"):
            await self.act(workspace, op, getattr(self, op)(workspace))

    async def run(self, days: int) -> Outcome:
        for day in range(days):
            self.day = day
            for workspace in self.workspaces:
                self.card.outcomes[str(workspace.workspace_id)] = self.rng.choice(self.personas[workspace.index])
            await self.billing_night()
            for turn in range(3):
                for workspace in self.workspaces:
                    self.at(day, 60 * turn + 7 * workspace.index)
                    await self.random_turn(workspace)
        return Outcome(self.tape, self.violations)


async def money_inputs(create_test_user, create_billing_plan, count: int) -> tuple[list, list]:
    users = [await create_test_user() for _ in range(count)]
    plans = [
        await create_billing_plan(
            name=label,
            slug=f"{label}-{uuid4().hex[:8]}",
            monthly_price=price,
            included_minutes=minutes,
            price_per_extra_minute=rate,
        )
        for label, price, minutes, rate in PLAN_SPECS
    ]
    return users, plans


def exercised(tape: list[dict]) -> set[str]:
    labels = set()
    for entry in tape:
        op, outcome = entry["op"], entry["outcome"]
        if op == "subscribe" and outcome.endswith(":paid"):
            labels.add("subscribed")
        elif op == "topup" and outcome.endswith(":paid"):
            labels.add("topped_up")
        elif op == "refund" and outcome.endswith(":recorded"):
            labels.add("refunded")
        elif op in ("call", "late_call") and ":charged:" in outcome and not outcome.endswith(":charged:0"):
            labels.add("overage_charged")
        elif op == "change_plan" and outcome.startswith("change_plan:") and not outcome.endswith(":charged:0"):
            labels.add("upgraded")
        elif op == "renewal" and outcome.startswith("renewal:renewed:"):
            labels.add("renewed")
        elif op == "renewal" and outcome.startswith(("renewal:past_due:", "renewal:declined:", "renewal:failed:")):
            labels.add("renewal_declined")
    return labels


@contextmanager
def money_world(seed: int, db, client, users: list, plans: list):
    workspaces = [
        Workspace(index, user.workspace_id, user.user.email, [], [], [], None) for index, user in enumerate(users)
    ]
    with ExitStack() as stack:
        clock = stack.enter_context(time_machine.travel(START, tick=False))
        world = MoneyWorld(seed, db, client, plans, workspaces, clock)
        stack.enter_context(patch("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_API_SECRET", SECRET))
        stack.enter_context(
            patch("src.infrastructure.payments.cloudpayments.CONFIG.CLOUDPAYMENTS_PUBLIC_ID", "sim-pub")
        )
        for site in CARD_PROVIDER_SITES:
            stack.enter_context(patch(site, side_effect=world.card.provider))
        stack.enter_context(patch.object(dispatch_notification_task, "kiq", new_callable=AsyncMock))
        yield world


async def simulate_money(seed: int, days: int, db, client, users: list, plans: list) -> Outcome:
    with money_world(seed, db, client, users, plans) as world:
        return await world.run(days)
