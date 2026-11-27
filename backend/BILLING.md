# Billing model

Current implementation contract, synchronized 7 September 2026. Paths below are relative to
`backend/src/` unless stated otherwise. This describes accounting in the application, not audited
unit economics, tax certification or proof that the current production merchant configuration is correct.

## Money and its owners

Amounts are integer minor units with an explicit currency. A subscription purchases service and a
monthly minutes allowance; `credit_balance` is a separate prepaid wallet. Calls use available included
seconds before wallet-funded overage. The same wallet also funds rentals, tariff changes and renewals.
Cash received, wallet movements, service delivered and vendor costs are different measurements.
Cash and accumulated monetary columns use PostgreSQL `BIGINT`, including receipts, refunds and
partner allocations. A valid large bank transfer must not overflow a 32-bit invoice-era column.

| Concept | Owning symbols | Contract |
| --- | --- | --- |
| Tariff terms | `services/plan_catalog.py`, `models/billing.py:BillingPlan` | Price/allowance changes create a new version; existing references keep their terms. Presentation can change without repricing. |
| Wallet | `services/ledger.py:apply_balance_delta`, `apply_call_charge` | Both enter the same locked ledger writer. Every movement creates a signed `BalanceEntry`; the wallet equals its ledger sum. |
| Billing period | `services/subscription_period.py:retime_period`, `grant_period`, `renew_period` | The paid service period is distinct from the usage cycle that refills the bundle. |
| Usage cycle | `services/usage_cycle.py`, `services/call_billing.py:checkpoint_usage_cycle` | Live subscription counters coexist with durable `SubscriptionUsageCycle` history for late settlement. |
| Status and retries | `services/subscription_state.py:transition` and retry helpers | Customer nonpayment, provider failure and an unknown charge outcome have different consequences. |

The RU public offer in `plan_catalog.py:PLAN_CATALOG` is Росток: ₽9,900 / 500 minutes / ₽25 overage,
Дерево: ₽19,900 / 1,000 minutes / ₽22 overage, Оазис: ₽49,900 / 2,500 minutes / ₽20 overage.
Prices are monthly and overage remains second-metered. The website's daily-call labels assume two-minute
calls over 22 working days; they are workload guidance, not call limits or guaranteed savings.
Catalog reconciliation at backend startup creates new versions without migrating subscriptions,
issued payments, call captures or their counters. Existing subscriptions renew on their pinned terms.
An explicit tariff change follows the usual proration/scheduling rules and cannot restore an archived
offer. BY/KZ commercial terms require their own currency/provider catalog, not RUB conversion.
Deploy the matching public frontend and refresh the demo's indexed `about-alloya.md` attachment;
changing the source file or restarting the backend does not reindex the demo knowledge automatically.
Verify returning-browser navigation as well as a fresh page: cached prerendered pricing HTML can
retain the previous public offer until revalidation. A fresh server response alone does not prove freshness.
Preserve previous documents and paid contracts; do not rerun the general seed or bulk-reprice accounts.

The ledger clamps a debit to the available wallet, records the uncovered amount as
`BalanceEntry.shortfall_minor`, and returns the actual movement. A shortfall is evidence requiring
reconciliation, not permission to charge a saved card or silently write off a customer obligation.
A system credit (`ledger.py:SHORTFALL_RECOVERING_REASONS`: plan-change credit or refund, renewal-reserve
release, rental refund) pays down the outstanding shortfall before any of it reaches the wallet and records
the payback as a negative `shortfall_minor` on its own entry, so `ledger.py:outstanding_shortfall` (the
column's sum) is what the customer still owes. A customer top-up is never taken for it. The financial
archive, the daily digest and the wallet check read that outstanding amount, not the historical debits.
`taskiq/tasks/billing.py:reconcile_wallet_ledger_task` checks active wallets against their ledgers.

## Calls, cycles and the spend cap

`handlers/call.py:_handle_start_event` calls `services/billing.py:capture_call_billing` before connecting
the assistant media provider. Financial admission defines billable start: after acquiring the
workspace/subscription lock, capture samples one instant and rechecks entitlement and the spend cap.
A compare-and-set captures `Call.started_at`, `billing_plan_id`, `billing_cycle_start`,
`billing_included_seconds` and currency together. The handler uses the returned persisted start
as its duration origin; database lock wait is not billed. Refused admission writes no start or terms.
Repeated capture returns the original snapshot/start without admitting or repricing the call again.
`handlers/call.py:CallWebSocketHandler._capture_call_end` captures the wall and monotonic end instants before
draining admitted work and cost writes, preserving an earlier transport end. Primary duration and the
captured human-transfer leg both stop there on normal and error paths. Post-call inference, persistence
and cleanup time never extend either duration.
Settlement uses that immutable tariff version and starting cycle, not whichever
tariff or month is current when the call ends or a retry finally succeeds.

`services/billing.py:settle_call_usage` locks the workspace and subscription, checks/claims the unique
`CUSTOMER_CALL_CHARGE` event, consumes the recorded cycle's remaining bundle and calls
`apply_call_charge` atomically. Overage is `billable_seconds * price_per_extra_minute // 60`.
Concurrent calls share that cycle; capture does not reserve a separate bundle for every call.
Old-cycle settlement updates its historical odometers without consuming the new month's counters.
The event retains calculated and applied amounts; the returned charge is the actual wallet debit.

Low-wallet alerts follow positive calculated overage or a paid rental renewal, not a package-only
call or free rental. An admitted overage still qualifies if settlement cannot collect the full charge.
`models/billing.py:mark_low_balance_alert` owns the threshold and 24-hour cooldown under the existing
financial lock. `taskiq/tasks/billing.py:notify_low_balance_task` rereads the current wallet and currency,
skips a recovered balance and invokes the shared notification dispatcher without a second payload queue.
The message distinguishes wallet-funded overage/rentals from included minutes; zero wallet balance
alone does not block package-covered calls. Delivery is not atomic with concurrent top-ups, and channel
acceptance does not prove receipt by the owner.

`price_running_total` and settlement use the same captured-term calculation. A legacy call without
captured terms receives a recorded zero-charge waiver (`missing_billing_terms`). At settlement,
missing history for an already captured call is an error, never an excuse to price it at today's tariff.

`PaymentReconciler.reconcile_failed_settlements` retries marked failures within its bounded
`LOOKBACK`. Calls cut off by our wedged-call recovery are not converted into recoverable customer
revenue. Transfers include the connected human conversation, not silence after the last peer leaves.

Usage rolls monthly on `usage_anchor_day`, independently of `billing_anchor_day`.
Pure reads treat a stale live cycle as unused; writers checkpoint before rolling. `grant_period`
starts a fresh usage cycle for activation; `renew_period` extends service and rolls only when the
usage month is actually due. Recovery of an ACTIVE/PAST_DUE subscription through a customer
checkout (`_activate_or_create_subscription`) retimes the period from the payment and keeps the
running usage cycle while its month is current (`usage_cycle.py:cycle_is_current`) — the bundle a
dunning window already rolled is not minted a second time and the spend odometer keeps counting;
a lapse longer than the cycle's month starts a fresh cycle. Early renewal does not reset current usage. Tariff changes use
`rebase_bundle_usage` and `elapsed_share_of_bundle_delta` for the elapsed share of the allowance
difference; the usage anchor and spend odometer survive it, and no fresh monthly bundle is minted.
The shared calculation lives in `usage_cycle.py:elapsed_share_of_delta`. A funded tariff boundary
inside a usage month is carried on the ALLOWANCE, never on the odometer:
`usage_cycle.py:cycle_allowance_seconds` blends the two tariffs by the elapsed share at that
boundary, so the allowance is `new*(1-e) + old*e` before any carried credit. Consumption remains
non-negative. The blend stays live for the rest of that usage month —
`previous_plan_id` is the record that funds it, and a financial write reads it without ending it.
Only a live plan write ends it: an immediate upgrade (`payment_plan_change.py:change_plan`) and a
plan purchase (`payment_settlement.py:_activate_or_create_subscription`) settle the outstanding
share through `usage_cycle.py:settled_bundle_seconds` before clearing the terms. This calculation
subtracts the current cycle's `cycle_bundle_credit_seconds` from its live used counter, then adds
the prepaid share and, for an immediate change, the elapsed allowance delta. Only this intermediate
is signed. `usage_cycle.py:rebase_cycle_bundle` stores its positive part as used seconds and its
negative part as non-negative allowance credit. Discarding the negative part loses funded seconds:
the incoming bundle does not bound or replace that entitlement. At a half-month change, unused old
Росток (1,000 minutes) to new Росток (500) retains 750 minutes; old Дерево (3,000) to Оазис (2,500)
retains 2,750. Direction follows monthly price, so both can be immediate changes despite fewer minutes.

The credit is seconds, not wallet cash or a second monthly grant. Entitlement adds it to the current
allowance. Consumption increments the live used counter and historical consumption; it does not
also decrement the credit. A later change subtracts and replaces the existing credit, so repeated
changes compose without minting or forfeiting seconds. Early renewal and current-cycle recovery
retain it. Stale-cycle reads ignore it; `usage_cycle.py:start_usage_cycle` clears it on rollover or a
fresh grant. `test_subscription_lifecycle.py:test_every_live_plan_write_decides_the_prepaid_blend`
holds live-plan writes to the existing owners; the scheduled-plan-change and checkout-recovery
keepers exercise consumption below, at and above the rebase credit.

History keeps actual, non-negative consumption separate from signed `bundle_adjustment_seconds`.
Rebasing changes the adjustment only by the change in the stored live used counter; credit is not
historical consumption. New calls capture historical consumption plus remaining entitlement,
including credit. Old call snapshots keep their grant and rate, and duplicate capture changes neither.
No call or history column is added. Capture uses its single post-lock instant for the tariff, included allowance,
spend cap and paid/grace/hold expiry (`billing.py:is_paid_through`). A queued stream request has
not yet acquired billing terms; capture is not a historical-timestamp API.
If the monthly anchor coincides with the tariff boundary, the regular rollover supplies the new
month; it does not rebase the preceding month's consumption into the new one. A later rollover
preserves adjusted history for late settlements without moving the new month's bundle or spend.
No boundary adjustment changes wallet cash.

Migration `c2f7a9d41e60` adds non-negative credit with a zero default. Old code ignores it, so
the first release needs the one-time [maintenance cutover](../helm/README.md#billing-credit-cutover)
before its migration; normal rolling deployment is not safe. This is an operator procedure, not
an automated Helm check. With nonzero credit, use a forward repair: retaining the column does not
make old code safe, and downgrade refuses to drop funded credit under a table lock. Never zero
credit merely to enable rollback. The migration does not reconstruct previously discarded credit;
any historical correction needs the original terms, transition timing and usage evidence.

`CAPPED_SPEND_REASONS` includes call charges, rental charges and rental refunds. Top-ups, subscription
fees, tariff-change movements and refund clawbacks do not move this odometer. `spend_cap` is a
monthly admission threshold over recorded spending, **not a hard reservation or guaranteed maximum**:
already admitted concurrent calls and rental renewals can cross it. `resolve_entitlement` applies it
to new calls; `rental_admission` applies it to new rentals. Pricing never discards included seconds
merely because the cap was reached.

Rental setup and the first month use the wallet; subsequent charges follow
`services/rental_period.py:schedule_next_rental_charge`, a calendar month anchored on the day the
paid month started — the attach, pool claim, revival or last due date — never on the row's
creation, so a reclaimed or revived number is billed a full month from its charge. Renewal is
cap-exempt to preserve an existing number, but still requires wallet funds and a subscription that
will outlive the month (`billing.py:rental_renewal_allowed`: ACTIVE/PAST_DUE, not cancelling, paid
through); otherwise the number is suspended instead of buying a month the customer will not use.
Attaching a number follows the wider `rental_fulfilment_allowed` (a scheduled cancellation still
permits fulfilment within paid coverage). Suspension and the later release each notify the owner
(`PHONE_SUSPENDED`, `PHONE_RELEASED`) with the amount, the grace period and the way back; the
grace/release path and `PhoneNumberService.revive_suspended_phones` manage recovery. Trial
workspaces can claim eligible pooled numbers, not purchase new ones.

Fresh rental attachment reserves wallet funds before carrier I/O and rechecks the financial owner
on return. `PhoneNumber.rental_reservation_id` identifies the original wallet debit, whose ledger
detail captures `usage_cycle_start`. Corrections use `apply_cycle_balance_delta` against that
recorded cycle, even after month-end. Pool claims have no upfront reservation and clear this ID;
their recovery must never refund a previous purchase of the same number. Missing legacy debit or
cycle evidence requires review rather than a guessed refund against today's cap.
A cancellation scheduled within paid coverage still permits fulfillment; an ended
subscription does not receive an active number. Clean failed-delivery compensation returns the
reservation once. An already acquired carrier number is pooled, with its real resource identity
and provider-reported or quoted rental estimate retained; customer compensation is not a vendor
refund. That includes a number bought whose routing then failed: the carrier adapter raises
`numbers.py:RentalAcquiredUnrouted` with the bought number, and `PhoneNumberService._record_acquired_identity`
writes it onto the provisional row before compensation, so it is pooled rather than deleted and left paid for at
the carrier. A late return after operational deletion can preserve only the unowned asset and reopen
the financial archive.

Rental compensation is a system credit: when a refund clawback left a shortfall, the returned
reservation pays it down first, so cash the bank already returned never becomes spendable again. The
manual hold that used to park such compensation is gone; legacy payments may still carry
`rental_compensation_pending`, which `resolve_receipt_review` keeps honouring. Account and workspace
deletion wait while a billable rental is still PROVISIONING (`compliance.py:RentalInFlightPreventsDeletion`,
409 on `DELETE /users/me`): the attach saga compensates against the row it reserved for, and deleting it
mid-flight stranded that reservation or left a bought number with no record.

## Payment attempts and actual receipts

`services/payment_purchase.py:PurchaseMixin` creates a durable PENDING attempt before provider I/O.
Every purchase route that can move money, including the SBP QR for a subscription, requires a
verified owner (`tests/security/test_auth_verification_gate.py` is the completeness matrix).
Reuse/debounce is scoped to the requested terms, provider and channel; a different request is not
the same attempt. An identical initial card checkout reuses its pending order throughout the
existing card lifetime (`payment_lifetime.py:pending_can_still_settle`), not just the double-click
debounce window. Missing setup data still means wait; an unknown result never permits replacement
merely because the normal lifetime elapsed. Provider returns, webhooks and polling converge on
`services/payment_settlement.py:process_payment_webhook`; late setup data cannot downgrade a
payment already settled by a webhook.

`services/payment_recovery.py:payment_response` projects persisted payment outcomes for the
overview and history. Browser success/fail return parameters are navigation hints, never receipts.
The overview exposes the actual unresolved card attempt or blocking renewal separately from its
ten recent payments, and the UI pins it once in history. `can_topup` retains the existing non-trial,
non-cancelled UI eligibility and applies the unresolved-card guard to the customer's own attempts
(`payment_purchase.py:unresolved_card_payment` excludes renewal charges); a normal pending renewal
does not by itself forbid a wallet top-up, and a renewal charge whose outcome is unknown no longer
stops the customer paying another way (`PlanChangeMixin.renewal_awaiting_customer` gates the recovery
checkout and invoice only on renewals that still await the customer). Settling the blocker restores only actions the next DB
overview allows. Multiple unresolved attempts are surfaced one at a time, oldest card attempt first.
`api/billing.py:check_payment_status` is an owner-only, rate-limited check of the existing attempt;
it cannot create a checkout or charge. `PaymentService.check_payment_status` releases the read
transaction before provider I/O, verifies the returned payment identity, then re-enters the existing
locked settlement owner. CloudPayments is queried by our Payment UUID (`InvoiceId`), not the opaque
hosted-order ID. Wire checks reuse the channel-specific poller; Точка SBP B2B remains webhook-only.
The mounted billing tab refreshes the DB overview every 30 seconds while visible and on focus,
page restore, network return and socket reconnection. Concurrent refreshes share one request;
unmount aborts it and removes listeners. This never checks the bank or starts a payment automatically.
After a user-requested status check or mutation, the tab reads a new overview, not an older in-flight
snapshot. A failed overview read withholds stale financial controls and offers a DB-only retry.

Authentication, authorization holds, and ambiguous bePaid attempt lists are not paid outcomes.
They retain the existing unknown-outcome lifetime guard; no new charge is offered while unresolved.
Purchases recheck that guard under the workspace lock. Existing secure payment/invoice links are
exposed only within their normal lifetime and without an unresolved result. A status check returning
no new evidence keeps the existing state. Provider-confirmed declines differ from setup/expiry
failures; raw provider errors and tokens never become recovery copy. `Subscription.next_retry_at`
is displayed as the next renewal attempt, not a promise of a charge or service admission.

`services/financial_lock.py:lock_payment` acquires Workspace first, or FinancialArchive when the
workspace is gone, before locking Payment. `lock_workspace_subscription` applies the same workspace-
first order to purchases, renewals, call capture/settlement, wallet writes and rental lifecycle money.
PhoneNumber locks follow the financial owner. Preserve this order in compensation and recovery too;
opposite ordering can deadlock with another financial writer or operational deletion.
Provider calls run outside these locks. A bank-status cross-check commits before polling and
re-enters settlement with refreshed locked state, so a concurrent refund or cancellation wins
according to the stored state rather than an old ORM copy.

`Payment.amount` is the requested bank amount. `received_amount` is the amount recognized on the
payment, in its currency; `wallet_credit_minor` records new cash actually credited to the wallet.
`service_period_start/end` and `Subscription.funding_payment_id` identify funded service.
`services/payment_receipts.py:received_amount` and `received_amount_expression` read the explicit
amount first, then legacy `provider_data.amount_paid`, then the requested amount. The legacy
fallback and amount-less invoice-status confirmations are not independent proof of physical cash.

Settlement distinguishes these cases:

- Card amount/currency mismatch fails closed, retains the financial anomaly and grants no service
  or new wallet cash. A wire currency mismatch remains under reconciliation. Never store actual
  foreign-currency cash as an amount denominated in the expected currency.
- A matching, sufficiently funded tariff purchase/renewal grants service; only excess cash goes to
  the wallet. Renewal must still match the subscription, its current or scheduled tariff, and the target period. Rented numbers keep their `rental_anchor_day` across February clamps (`rental_period.py:start_rental_month`).
- A short bank transfer against a tariff invoice keeps the invoice PENDING. Same-currency receipts
  accumulate (`payment_receipts.py:collected_receipts`) until they reach the invoice amount; the invoice
  then settles once, excess cash goes to the wallet and every receipt is recognized. A stranger's small
  transfer quoting the invoice number cannot close it, and the daily digest lists the open receipts.
  An invoice that fails or expires with cash collected settles that cash to the wallet
  (`SettlementMixin._handle_payment_failed`) rather than stranding it. Top-up invoices credit what arrived.
- A redundant purchase or stale/cancelled renewal that cannot fund its intended service returns any
  reserved wallet credit and credits actual received cash to the existing wallet. It does not grant a
  partially funded period or replace independently paid service.
- A top-up credits cash without granting service. Trial top-up is blocked.
- If the workspace/wallet no longer exists, receipt is retained for financial review. There is no
  account resurrection, invented wallet credit or automatic bank refund.

A bank invoice is not a physical receipt. `PaymentReceipt` deduplicates by
`(payment_provider, provider_receipt_id)`, retaining actual amount/currency, `recognized_minor`,
`resolved_at` and an external `resolution_reference`. `observe_bank_receipt` can associate a
receipt with an earlier invoice-status settlement without crediting it twice. Additional
post-settlement cash remains unallocated and under review rather than changing the original
payment's booked allocation or a closed partner statement. Without a physical receipt ID,
two equal transfers cannot reliably be distinguished; statement reconciliation remains necessary.

`Payment.reconciliation_required` and unresolved receipts are operational obligations. They reach a
human: `taskiq/tasks/billing.py:financial_review_digest_task` (daily, after the reconcilers) mails
`CONFIG.EMAIL_OPS` one digest collected by `services/financial_review.py:collect_financial_review`
and rendered through the shared email frame by `services/email.py:send_financial_review_email` whenever anything is open —
flagged payments, unresolved receipts, unknown charge outcomes, pending payments past their settle
window, parked subscriptions, billing-invariant violations, wallet/ledger drift and shortfalls,
archives with obligations, suspended and pooled numbers, partners whose previous month is not
closed. A quiet book sends nothing.
`resolve_receipt_review` records trusted external proof only: no transfer, wallet credit or
partner-allocation rewrite. Return unapplied excess cash manually through the bank; do not feed
that return into a refund of already allocated service. The bounded live/closed-payment review
queries and procedure are in [the financial retention runbook](../legal/financial-retention-runbook.md).
Resolving one receipt does not clear another obligation, including a refund exceeding subsequently
confirmed cash or an outstanding rental-compensation review.

## Renewal, access and tariff changes

`services/billing.py:renewal_price` supplies the current price; `renewal_credit_for` applies the
payment-method policy to the selected renewal price, including a scheduled tariff in the overview.
Card renewals can combine wallet credit with a saved-token charge; the wallet portion is reserved
before provider I/O through `reserve_renewal_credit`. Wire renewal uses the wallet only if it covers
the whole price; otherwise it issues a full-price invoice and leaves the wallet available for usage.

`process_subscription_renewal` / `process_wire_renewal` recheck due date, cancellation, retry date
and `_covering_payment` under the workspace/subscription lock. A PENDING payment covers a period,
blocks a tariff change or counts against the wire pile-up cap only while it can still settle
(`services/payment_lifetime.py:pending_can_still_settle`: card 24 h, wire invoice 21 days, SBP QR
2 days, an unknown card outcome indefinitely); an abandoned checkout or expired QR cannot stop the
renewal sweep for good. Settling a renewal from any path supersedes sibling PENDING invoices for the
same period (`renewal_settlement.py:supersede_pending_renewals`, `superseded_by_settlement`); cash
that later lands on a superseded or otherwise unfundable invoice credits the wallet and never buys
the period twice. A renewal attempt carries its target
service period. `settle_renewal_payment` and `settle_renewal_from_credit` own the period/invoice
grant. A reserved credit is released idempotently on failure or when the payment cannot fund its
target service; after deletion it remains an archive obligation instead of reviving a subscription.

Saved-token charging is for subscription renewal, **not automatic overage collection, wallet
replenishment or a tariff-upgrade charge**. A token is retained only from a successful card-funded
service grant on the same provider; top-up does not replace it. Cancellation clears it.
`ChargeOutcome.UNKNOWN` leaves the payment PENDING and applies the explicit
`UNRESOLVED_CHARGE_HOLD`: no new charge key, no decline ladder. The reconciler does not expire an
unknown outcome into a failure merely because no bank record is returned; ops must resolve it, and do so by recording
the provider cabinet's verdict with `scripts/resolve_unknown_charge.py`, which feeds it through the normal settlement
(`payment_settlement.py:SettlementMixin.resolve_unknown_charge`): `--charged` settles the renewal under the cabinet's
transaction id without charging the card again; `--not-charged` fails the attempt through the decline ladder, so the card
is retried under a new key instead of the customer staying blocked behind a payment nobody can settle. The owner's
notice follows the provider's `declined` flag: a bank decline says so, a charge that never reached the bank says the
payment could not be taken. Meanwhile the customer may top up or pay the tariff by another method; a renewal settled
for the same period never supersedes the unknown charge (`renewal_settlement.py:supersede_pending_renewals` skips it),
so a late bank success still settles — as wallet credit, since the period is already paid.
A payment the bank reported but we could not apply — `amount_currency_mismatch`, `plan_price_mismatch` or
`plan_not_found` (`payment_metadata.py:FINANCIAL_REVIEW_ERRORS`) — fails and waits for one recorded verdict, and until
then it holds a closed account's financial archive open and sits in the digest's own section. Ops records it with
`scripts/resolve_payment_review.py` (`payment_settlement.py:SettlementMixin.resolve_payment_review`), which refuses a
verdict the ledger contradicts: `refunded` needs refunds covering the captured cash and can record the bank refund
itself; `applied_to_wallet` settles the captured cash through the normal success tail as a top-up, without granting
the tariff, and only in the workspace's currency while the account exists and nothing was refunded; `not_captured`
needs no recorded refund or receipt. The verdict is financial metadata (`PAYMENT_REVIEW_VERDICT_KEY`), so it survives
the archive's trimming, and a later receipt review does not re-flag the payment
(`payment_receipts.py:payment_needs_reconciliation`).
Both card and wire reconciliation counters describe the persisted payment state after settlement,
not the provider's incoming success label. `reconciliation_required` is counted separately: a
reported receipt can leave a payment failed or pending when its amount or currency is inconsistent.

`has_paid_coverage(subscription, now)` tests the actual paid-period end. Use it with the relevant
status checks for already-covered cash allocation, tariff changes, cancellation/resumption and
billing action flags. `is_paid_through` is the broader **entitlement** test: the paid period plus
`RENEWAL_GRACE`, or an explicit entitlement hold. Despite its name, it is not proof that a period
was paid. Grace must not masquerade as paid coverage and block recovery checkout.

**A retry date schedules; only an entitlement hold promises.** `Subscription.next_retry_at` is what
the sweeps select on and never grants service by itself. Every promise is an explicit
`hold_entitlement(until, reason)` written by the ladder helper that makes it
(`subscription_state.py`): `CARD_RETRY` for each rung of the card decline ladder, `PROVIDER_RETRY`
while our own bank/provider API keeps failing, `INVOICE_TERM` for the **first** invoice of a wire
ladder, `CHARGE_OUTCOME_UNKNOWN` for the unresolved-charge hold. Re-issued wire invoices and
`schedule_wire_invoice_retry` carry no promise: a customer who let the first invoice term lapse is
blocked until cash arrives, and cannot be admitted and blocked in alternation (measured before the
split: 65 served days and seven on/off flips over a 94-day ladder; after it: 14 served days, one
transition). Provider-retry exhaustion parks the subscription with `park_for_provider_recheck`
(a weekly `next_retry_at`, no hold), so it stays reachable by `retry_past_due_subscriptions_task`
and appears in the ops digest instead of being stranded.
ACTIVE/PAST_DUE service retains its bundle during entitlement windows. When an unresolved-charge hold
expires, new calls are payment-pending blocked rather than silently moved to wallet-only overage.
Without such a hold or paid-service promise, a non-cancelled subscription may use its wallet
without included minutes. CANCELLED stays blocked even with wallet money.
The overview exposes `included_seconds_remaining` from this same entitlement decision to both
dashboard and billing UI. Call admission is separate: reaching the spending cap blocks new calls
without erasing an otherwise valid bundle. The browser does not reconstruct entitlement from dates.

Customer declines advance `schedule_dunning_retry`; wire issuance advances `note_unpaid_invoice`,
and failure of that same invoice uses `schedule_wire_invoice_retry` without counting it twice.
Provider issuance failures use the separate `schedule_provider_retry`; exhaustion parks for ops
with a weekly recheck instead of cancelling for a bank outage. The owner is told on the first
decline of a ladder and again when the subscription enters PAST_DUE (`DunningStep.owes_a_notice`),
never on every rung. A wire customer whose wallet covers the whole price at any rung — including
the last reminder — renews from credit. **Exhausting either ladder suspends, never cancels**
(`subscription_cancel.py:suspend_subscription`): the subscription stays PAST_DUE with
`access_suspended_at` stamped once, calls are refused, rented numbers are held SUSPENDED until the
termination date, the owner is told the date, and the retry sweep re-attempts weekly so a late
card payment or wire transfer still recovers the account. Termination — `cancel_subscription`,
number release — happens only when `termination_due` (more than `TERMINATION_FLOOR`, 60 calendar
days after suspension) at the top of `process_subscription_renewal`; this is оферта 14.3 verbatim,
and the card ladder used to cancel and pool a customer's business number about 16 days after the
first decline. Any settlement that grants service restores access (`retime_period` →
`restore_access`) and revives the held numbers. The constants and helpers in `subscription_state.py`,
not a hand-counted date example, define the ladders.

`services/payment_plan_change.py:plan_change_direction` compares full tariff prices, not rounded
prorations. For an immediate UPGRADE, `compute_plan_change_quote` supplies both preview and execution;
the prorated net charge requires sufficient wallet funds. A DOWNGRADE preview reports zero immediate
charge and credit — `subscription_schedule.py:schedule_plan_change` records
`pending_plan_id` and nothing moves: no credit, no amendment invoice, no bundle rebase, and the
customer keeps the current plan for everything the period paid for. The renewal sells the next
period at the scheduled plan (`load_scheduled_plan_change`, resolved by slug so a price change
carries the schedule instead of cancelling it). Issued payments honor their captured version even
after repricing or withdrawal; availability is checked when selling, not again when accepting money.
The pending-renewal overview uses those captured terms too, rather than advertising today's catalogue
price for an invoice already issued.
`renewal_settlement.py` records the funded plan and period. Whenever the renewal actually changes the
tariff, `subscription_period.py:preserve_prepaid_terms` retains the preceding one; `effective_plan`
serves it until the new period starts, without a timer or database mutation at that instant, and a
renewal recovered late keeps those terms instead of dropping the blend it just funded. Entitlements
read the blended allowance for the rest of the usage month; the terms end at the next live plan
write, or at the first checkpoint in a cycle that no longer contains the boundary. Call snapshots
and customer-facing subscription responses agree with the projected allowance and effective tariff.
Pending renewals and prepaid periods block tariff edits, including cancellation of the tariff switch.
An unpaid selection remains cancellable after coverage expires; the overview's
`can_cancel_scheduled_change` is deliberately independent of permission to buy or change a tariff.
The upcoming funded tariff remains visible in the overview. Cancelling within actual paid coverage
schedules termination at the end of all paid coverage; after it
ends, cancellation is immediate even if grace still permits calls. Resumption only clears a
scheduled cancellation while the paid period remains. Neither action executes a refund. The overview
tells the customer which of the two a cancellation will be before they confirm it:
`cancel_is_immediate` comes from the same `payment_plan_change.py:cancellation_is_immediate` rule the
endpoint applies, and `numbers_released_by_cancel` counts the rented and forwarding numbers, suspended
ones included, through the query the release itself uses (`phone_number.py:releasable_phones`).

`services/invoice.py:InvoiceService` records service and applied credits separately. Wallet-funded
renewals/upgrades finalize with zero remaining external amount; this is not an unpaid invoice.
Number allocation is serialized for the shared monthly sequence. An internal `Invoice` or bank
payment request is not itself a fiscal receipt or proof of correct VAT treatment.

## Refunds and partner accounting

Bank refunds are manually authorized and executed. `record_refund` records the completed
provider-scoped operation; it does not send money. A stable refund ID is required.
`_apply_refund` writes positive deltas to `PaymentRefund`, deduplicated by
`(payment_id, provider_refund_id)`; `refunded_amount` is the cumulative cache. Known/succeeded
payments cap the applied total to recognized receipts, not the invoice face value. A refund
arriving before settlement is retained and applied against later funding; it is not discarded
because the success event arrived second.

Customer clawback is **sequential, not proportional to the refunded share of the payment**.
`_apply_refund` first claws the incremental part of cumulative refunds covered by
`wallet_credit_minor` (legacy top-ups fall back to received cash). It then claws
`min(newly_refunded - wallet_claw, max(0, _plan_change_adjustment(payment)))` for a tariff payment.
The signed adjustment nets that payment's tariff-change credits, charges, returned charges and
earlier credit clawbacks, including recorded shortfalls. It is not a payment-ratio allocation.

A full refund of a historical payment still claws its remaining positive adjustment, but does
**not** return its consumed renewal reserve or wallet-funded upgrade, and does not cancel newer
service. Only when `_settle_refunded_service` establishes that the fully refunded payment funds
current ACTIVE/PAST_DUE service does it return a net negative adjustment (wallet-funded upgrade),
release that payment's remaining renewal reserve, cancel the subscription and release rented
numbers. These returns credit the wallet; they do not send another bank refund. A **partial**
service refund leaves access unchanged and requires an explicit operational decision.

See [the refund runbook](../legal/wire-refund-runbook.md) for authority, external proof and execution.
Do not double-return the same value as both bank cash and a freely spendable tariff-change credit.

`services/partner.py:_close_one_month` freezes per-payment
`PartnerCommissionAllocation` evidence: customer, currency, net receipt basis, refunds already
accounted for, original rate/bonus and booked commission. `_refund_reversals` uses this allocation,
not today's tier. Unlike customer clawback, `refunded_commission` is proportional to the original
booked commission and its net receipt basis, excluding refunds already accounted for at close.
Later windows book only the difference between cumulative bounded reversals;
missing historical allocation requires reconciliation rather than a guessed commission.

Statements remain per currency, while tier standing is held per partner through
`services/partner_tier.py:hold_tier`. Negative commission carries forward; zero-payable statements
settle at zero. Closing a customer or partner does not erase this evidence. Payment attribution
and original allocations survive operational deletion. `FinancialArchive` preserves the partner's
bonus start, held tier and below-threshold clock. The same monthly close locks the live workspace
or its archive using the original workspace UUID, never the archive's row ID. `partner_closed_through`
advances atomically with every completed monthly close, including months without a statement.
Bounded catch-up sweeps resume after that boundary (or a later legacy statement), so long inactive
gaps neither starve later receipts/refunds nor replay old tier transitions. Deletion retains the
cursor; an unresolved close does not advance it. Deletion does not
close the current month early: attributed pending orders remain open obligations, and subsequent
receipts and refunds enter their normal monthly windows. New orders after the referral is removed
do not acquire the former partner's attribution. Archived closes reopen financial reconciliation,
not customer access or promotion notifications. The agreement and versioned
`COMMISSION_SCHEDULES`, not copied percentages here, define commercial terms.

## Financial deletion and release cutover

`services/financial_retention.py:stage_financial_archive` runs inside `services/user.py:UserService.delete_user` for each solo-owned workspace, after the
active-call gate. Account deletion is the only serving owner of workspace erasure. Operational PII is erased; minimal financial identity, a closing wallet snapshot,
service evidence and durable UUID histories remain. Pending payments, receipt/payment anomalies,
unclaimed wallet value and partner obligations require explicit reconciliation. Late activity
reopens obligations without granting customer access to retained rows.

`FinancialRetentionService.purge_closed_archives` checks bounded closed-archive batches, related
partner/customer evidence and the latest financial activity. Baseline retention is five full years
after the applicable reporting year, extended for unresolved obligations and later activity.
Active-wallet ledgers are never partially purged. See
[the retention runbook](../legal/financial-retention-runbook.md) for review/resolve paths and local-law caveats.

**The financial-history migration needs a drained financial-writer cutover, not a mixed-version
rolling release.** Blocking deletion alone is insufficient: old call settlement, refunds, renewals
and partner close can also write history without the new capture/allocation contract.

The annual-billing removal also drops columns used by old processes: it must not run in a
pre-upgrade hook while those processes still serve traffic. Before that migration, verify there
are no annual subscriptions or unsettled annual payment obligations; any such rows require an
explicit conversion that preserves paid coverage, not merely dropping their interval columns.
The prepaid-tariff migration adds a nullable reference only. It cannot reconstruct terms already
overwritten by an earlier deployment; reconcile affected early renewals against issued invoices.
An already-applied financial-history revision does not rerun because its source changed: verify
its data postconditions separately instead of treating the Alembic revision as evidence of backfill.

1. Record the UTC cutover window and reconciliation checkpoints. Hold new calls and financial
   mutations, pause scheduled producers, and drain queued/in-flight financial work and existing
   calls on the old version. Include backend requests/webhooks, Taskiq renewals/reconcilers/rentals/
   partner close, call settlement and manual financial scripts. Do not cancel a bank request in flight.
2. Confirm no old financial writer remains before the migration hook runs. Apply the migration and
   upgrade every backend/worker writer before resuming. Do not fabricate missing historical call
   captures from current tariffs or treat a successful schema upgrade as proof of historical allocation.
3. Webhooks refused during the gap must not receive a false HTTP 200. Do not rely on bank retries
   spanning the drain: Tochka documents 30 retries at 10-second intervals, approximately five minutes.
   For missed account transfers it prescribes statement retrieval. This is shorter than our maximum
   live-call drain. [Tochka webhook contract](https://developers.tochka.com/docs/tochka-api/opisanie-metodov/vebhuki).
4. Reconcile bank statements/receipts and refunds across the entire gap, including already-SUCCEEDED
   invoices with a second transfer and unmatched receipts. Pending-only polling cannot recover these.
   Replay verified results through the current settlement path with the real provider, receipt ID,
   amount and currency; resolve discrepancies with external proof before declaring cutover complete.
5. Verify wallet/refund ledgers, current and historical cycles, receipt reviews and partner allocations,
   then resume producers/admission deliberately. Keep unknown outcomes open; never retry them as new
   charges. This procedure is a release prerequisite, not authorization to deploy.

`backend/scripts/activate_wire_payment.py` records a confirmed physical receipt against an existing
Payment, including an archived workspace. It requires `--payment-id`, `--receipt-id`, actual
`--amount-kopecks` and `--currency`; provider and service terms come from Payment, never today's
primary bank/catalog. It uses unified settlement with `skip_cross_check=True` only because ops has
already checked external bank proof. `--dry-run` does not execute settlement; exit 0 means recorded/
replayed (or dry-run), 2 invalid/missing/non-wire, 3 recorded but review required. Neither a new
Payment nor a direct service activation is created by the CLI itself. Follow
[the bank-failover reconciliation procedure](../legal/wire-provider-failover-runbook.md#41-запись-подтверждённого-поступления),
not the removed workspace/plan/default-price invocation.

## Regions, taxes and economic evidence

RU, BY and KZ are intended to be independent local deployments, not one cross-border wallet.
`Workspace.billing_currency`, tariff/payment/call/ledger currency checks and provider-scoped
identities prevent implicit conversion. RU wire/SBP paths are RUB-specific; bePaid is a BY rail.
TipTopPay/KZ remains a regional integration target, not an implemented adapter. Configure local
merchant credentials, fiscal documents, carrier, data residency and retention before launch.
A shared codebase or common AI vendor is not authorization to transfer RU customer data abroad.

Independent card replacement is not exposed by the current adapters. CloudPayments documents
token creation through payment or a small authorization; the current hosted-order flow does not
implement a separate binding/void lifecycle. bePaid documents hosted tokenization, but
`BePaidProvider.charge_saved` is still unsupported. The overview therefore advertises automatic
card renewal only for `payments/base.py:SAVED_CARD_CHARGE_PROVIDERS`, not merely because a token
exists. Do not simulate card replacement with a top-up or a zero-value subscription payment.
Merchant token-saving/recurring permissions and cancellation behavior need verification before
adding that independent flow. Official references checked 2026-09-10:
[CloudPayments](https://developers.cloudpayments.ru/),
[bePaid hosted token creation](https://docs.bepaid.by/en/integration/widget/payment_token/),
[bePaid status query](https://docs.bepaid.by/en/integration/card_api/transactions/status_query/).

**Merchant legal/tax status remains pending owner confirmation.** USN alone does not establish
VAT exemption: eligibility depends on the applicable year's conditions and income. Current
adapters still contain no-VAT receipt/invoice assumptions; validate them against the actual
merchant and fiscal-provider setup before live use. Do not infer that wallet-funded service needs
no further fiscal document simply because the top-up was receipted.
[FNS: VAT under USN](https://www.nalog.gov.ru/rn77/taxation/taxes/nds_usn/);
[refund accounting procedure](../legal/wire-refund-runbook.md).

`services/cost_tracking.py:CostService` stores cost events with their category and currency;
customer call charges are not supplier expenses. `record_rental_cost` stores signed proxies.
Their wallet-driven renewal, pool-claim and revival cadence does not establish a carrier invoice
or its billing period; even a zero net proxy is not proof of free rental. Customer rental charges
and refunds come from `BalanceEntry`, not a historical category reclassification. Historical rows
without provenance remain unverified. Do not present a complete margin while rental cost remains unknown.
Provider amount/currency and available FX provenance remain in cost detail;
unknown cost is not free cost. Agent runs with missing token measurements retain an unknown cost event under the attempted model, alongside any measured requests in the same run. `TelephonyCostReconciler` records voice, transfer and original-dial
marking independently, including zero/unknown verdicts so unpriceable calls do not starve the sweep.
LiveKit is a transport, not a carrier tariff: `REGION_CARRIERS` (`enums/telephony.py`, keyed by `CONFIG.REGION`) selects the estimator.
A customer BYOC trunk has no platform caller-leg voice cost; a platform-carried transfer can still
cost us. Marking is per initiated dial, including unanswered calls, under the estimator's stated
assumptions; transfer-attempt marking and optional carrier charges are not fully observed.

Tariff estimates, old measurements and cash collected are not an audited margin.
`backend/tests/manual/sim_unit_economics.py` is a scenario tool, not a profitability certificate.
It uses current registry/tariff inputs to price streaming STT → `VOICE_ANSWER_MODEL` → LiveTTS,
not historical STS or rescue. Conditional team, callback, ending, fraud, reflection and deduplication
estimates use their explicit serving role models, as does post-call analysis. Historical Alice/STS
registry rates remain available for old usage but do not price current scenarios.
It separates per-utterance recognition, generation context, submitted synthesis, interruption-history
recognition, conditional agents and transferred legs. Quantities/payloads are explicit estimates;
agent output budgets include billable reasoning, but LOW-reasoning fraud/reflection quantities have
not been recalibrated from measured usage and are not upper bounds.
`handlers/call_helpers/cascade.py:CascadeSession` and `services/cost_tracking.py:CostService` own actual usage.
Compare service revenue over its service period, wallet
usage separately, and include utilization, answer rate, native generation/retrieval/STT/LiveTTS, carrier/number
costs, original partner commissions, acquisition fees, taxes, infrastructure and support.
Preserve currency boundaries and expose missing costs. Standard inbound DID economics still need
the actual merchant's carrier invoice; no fixed historical ₽/minute table here substitutes for it.

## Verification

Behavioral coverage lives in `backend/tests/billing/` and `backend/tests/services/`:
money conservation, call capture/cycle crossing, receipt/refund arrival order, stale renewals,
tariff changes, partner reversals and account deletion. `tests/billing/test_dunning_horizon.py`
drives the real sweeps day by day for months under `time_machine` and asserts the horizon
properties directly (served-unpaid days, admission flips, invoices issued, sweep reachability).
The money UI is rendered per state by `frontend/scripts/audit-billing-states.mjs`, which stubs the
overview endpoint for every subscription status × provider × admission cell and captures the
controls, notices and screenshots the customer would see. Financial release review also
requires migrated-schema checks and the bank/merchant reconciliation above; a green suite alone
does not establish legal compliance or unit economics.
