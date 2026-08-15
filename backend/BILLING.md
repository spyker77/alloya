# Billing model

The one spec for how money moves in alloya. Reconstructed from code (July 2026); file:line references are the
source of truth — when they drift, fix the code or this doc, not your memory.

## Mental model

Two independent things, often confused:

- **Subscription** — a recurring *fee* (`plan.monthly_price` / `yearly_price`) that unlocks a **bundle of included
  minutes** for the current period. The fee is **not** money you hold; it buys a minutes entitlement.
- **`credit_balance`** — a separate **prepaid wallet** (kopecks) you top up. It pays for **overage** (calls past the
  bundle), **phone-number rentals**, *and* **paid-upgrade proration**, from one shared pool.

Calls draw from the bundle first (free), then from the wallet (overage). A tariff purchase never adds to the wallet;
a top-up never touches the subscription. Keep these two mental buckets separate and most confusion disappears.

## Every rouble is written down

`credit_balance` is no longer a number code adjusts wherever it likes. **`apply_balance_delta`
(`services/ledger.py`) is the only function permitted to write it**, and it records a signed
`BalanceEntry` for every move — so a wallet equals the sum of its ledger, and
`reconcile_wallet_ledger_task` re-derives all of them nightly and logs any drift. It also owns
`period_debit_minor`: only the reasons in `CAPPED_SPEND_REASONS` (call charge, phone rental and its
refund) move the spend-cap odometer, so subscription fees, top-ups and clawbacks deliberately do not.
A debit larger than the wallet is clamped to zero and the uncovered part is kept as
`shortfall_minor` — money owed is recorded, never silently forgiven.

This exists because the concept had 16 hand-written sites and credits never entered the ledger at
all, which is how a downgrade could mint wallet credit that a later refund never reclaimed. The
invariants are enforced in `backend/tests/billing/` rather than by convention.

## Refunds only reclaim what the payment actually gave

A **top-up** refund claws the wallet back by the refunded amount: that payment put the money there.
A **plan** refund is different — buying a plan never credits the wallet, so a plan refund reclaims at
most the `PLAN_CHANGE_CREDIT` a later downgrade minted out of that charge, computed from the ledger
(`payment.py:_unclawed_plan_change_credit`, netted against clawbacks already taken so two refunds
cannot reclaim the same credit twice). Without that scope a courtesy refund of a plan charge drained
the customer's unrelated prepaid call money and recorded a shortfall they never owed.

A **full** plan refund additionally cancels the subscription and releases its rented numbers.

## The five moving parts

| Field | What it is | Source | Watch out |
|---|---|---|---|
| `plan.included_minutes` | Free-minute bundle per period. Usage is read from the `period_bundle_seconds_used` counter below. | `models/billing.py`, `billing.py` | Lives on the **plan**, not the subscription → a plan swap changes the allowance retroactively for the current period. |
| `credit_balance` | Prepaid wallet (kopecks), one shared pool per workspace, DB-guarded `>= 0`. Written **only** via `apply_balance_delta`. | `models/billing.py`, `services/ledger.py` | **Calls, number rentals, and paid upgrades compete for the same money.** No per-purpose split. |
| `period_debit_minor` | Spend **odometer** for the period (kopecks spent). Only consumer: the spend cap. Moved by `apply_balance_delta` for `CAPPED_SPEND_REASONS` only. | `models/billing.py`, `services/ledger.py` | Resets to 0 **only on a successful period advance** (renewal / plan-interval change). Top-ups, subscription fees and refund clawbacks move the wallet but not the odometer — only usage and rentals count toward the cap. |
| `period_bundle_seconds_used` | Bundle **odometer** for the period (seconds of included time consumed). Incremented at settlement by the seconds a call actually drew from the bundle. | `models/billing.py`, `billing.py` | Resets on the **same condition** as `current_period_start` — a period advance or an interval change, never a same-interval downgrade (see Limitations). DB-guarded `>= 0`. |
| `spend_cap` | Optional **total-period-spend** ceiling. Blocks new calls when `period_debit_minor >= spend_cap`. `None` = no cap; minimum 1 kopeck. | `billing.py`, `schemas/billing.py` | It is a **total-spend** cap — rentals count toward it (they debit `period_debit_minor`). Rentals are not yet *gated* by it (see Limitations). |
| Phone rental | Setup + first month at attach, then 30-day recurring, from `credit_balance`. | `phone_number.py`, taskiq `billing.py` renewal | Draws the shared wallet and the cap odometer; gated by neither the cap nor the bundle — only status + an inline `credit_balance` check. |

## Subscription lifecycle

States: `TRIALING → ACTIVE → PAST_DUE → CANCELLED` (`enums/billing.py`).

- **TRIALING** — created at signup with `credit_balance = 0` (`services/user.py`). Admits calls only while trial
  minutes remain; **never falls through to balance** (`billing.py`). So during trial there is nothing to
  spend the wallet on — which is why **top-up is blocked during trial** (`payment.py`).
- **TRIALING → ACTIVE** — paying for a tariff. The payment carries a `plan_id`, so the webhook takes the *plan branch*
  (`payment.py`), which flips the sub in place: `status = ACTIVE`, fresh period, `period_debit_minor = 0`
  (`payment.py`). **It does not touch `credit_balance`.**
- **ACTIVE → PAST_DUE** — a renewal charge fails. Card renewals retry on the `[1, 3, 5, 7]`-day ladder
  (`subscription_renewal.py`); wire renewals get a 14-day grace (`:29`). `is_paid_through` allows a 1-day grace
  past `current_period_end` (`billing.py`).
- **PAST_DUE → ACTIVE** — a retry succeeds → period advances, odometer resets (`subscription_renewal.py`).
- **PAST_DUE → CANCELLED** — the retry ladder is exhausted (`subscription_renewal.py`). So PAST_DUE is bounded
  (~2 weeks), not an indefinite state.
- **CANCELLED** — blocked entirely (`billing.py`).

### Who actually charges the card — nothing does yet

**Card subscriptions do not auto-renew today.** This is the single largest known gap in billing; it is written
here because the code reads as if renewal works.

`process_subscription_renewal` never charges a card. It waits for the PROVIDER to charge and then processes the
webhook — so renewal requires a **delegated schedule** on CloudPayments' side, and we create none: checkout uses
the one-off `/orders/create` (`payment.py`, `create_checkout`). With no schedule, the task returns
`awaiting_provider_charge` while `is_paid_through`, then flips `PAST_DUE` and runs the retry ladder to
`CANCELLED`.

Delegating the schedule is only half the work, and shipping that half is WORSE than the current gap — the card
would be debited monthly while the subscription still lapsed, with no Payment row to reconcile or refund from.
The missing half is the read side:

- `_parse_webhook_data` (`cloudpayments.py`) reads only `TransactionId` and `JsonData`, never `AccountId` or
  `InvoiceId`, so a provider-initiated charge resolves to the ORIGINAL payment and is dropped as a duplicate.
- Nothing turns a recurring charge into a new Payment row or advances the period.
- `cancel_subscription` and `change_plan` make no provider call, and `CloudPaymentsProvider.cancel_subscription`
  has no callers — a cancelled customer would keep being charged.

What the vendor allows, verified against developers.cloudpayments.ru:

| Interval | Only available route | Constraint |
|---|---|---|
| Monthly | `/orders/create` with `SubscriptionBehavior: CreateMonthly` | the field accepts exactly `CreateWeekly` / `CreateMonthly` |
| Yearly | `/subscriptions/create` with `Interval=Month, Period=12` | needs the card token issued AFTER the first payment, so it cannot happen at checkout |

There is no annual `SubscriptionBehavior`; `SUBSCRIPTION_BEHAVIOR` (`enums/billing.py`) therefore maps monthly
only, and that omission is deliberate.

## Money flows

### Trial → paid tariff

Recurring **subscription activation**, not a wallet top-up. Unlocks `plan.included_minutes` for the new period; adds
nothing to `credit_balance`. To fund the wallet you top up *after* converting (top-up is blocked on trial).

### A call

1. Admission: `resolve_entitlement` (`billing.py`). Admits if trial minutes remain, or (paid) if bundle remains
   **or** `credit_balance > 0`, unless the **spend cap** is hit (`billing.py`).
2. Cost: `calculate_call_billing` (`billing.py`) — bundle minutes are free; overage = `billable_seconds *
   price_per_extra_minute // 60`. Billing reads the **uncapped** bundle so the cap never inflates a call's cost.
3. Settle: `_bill_and_settle` (`handlers/call.py`) → `debit_balance` subtracts the overage from `credit_balance`
   and adds it to `period_debit_minor` (`billing.py`).

4. Recovery: settlement is **atomic** — `settle_call_usage` prices and debits together, and is idempotent
   (an existing `CUSTOMER_CALL_CHARGE` `CostEvent` for the call short-circuits it), so a retry can never
   double-charge. If it raises, the call is left `billed_cost = None` with `cost_details[SETTLEMENT_FAILED_KEY]`
   and `PaymentReconciler.reconcile_failed_settlements` retries it for `LOOKBACK` (7 days), clearing the flag
   on success.

**A transferred call bills the whole conversation — but only the conversation.** Escalate keeps the bridge in
the room, so `duration` (and therefore the customer's minutes) covers the human↔human portion: the bridge and
the recording are the service. What it must NOT cover is dead air. Until 2026-08-08 the bridge only ended when
the *caller* left, so an operator hanging up first left the caller on a silent line to `MAX_CALL_LENGTH` — a
37s call could bill 900s, and `transfer_leg.seconds` booked all of it as operator carrier cost. The bridge now
ends when the last peer that actually connected leaves. Two consequences to expect in the numbers: revenue per
such call falls to the real conversation length, and our own Exolve cost falls with it.

**The operator leg is ours even when the caller leg was not.** `livekit_control.transfer_call` pins
`trunk_id=None`, so the transfer always rides the shared platform trunk — a BYOC-SIP call, where the customer's
own trunk carried the caller and we owe Exolve nothing for it, still owes for the operator leg. `_record_transfer_leg`
therefore runs outside the caller-leg happy path. That makes a BYOC call reachable by every sweep (it never gets
a `telephony_voice` event to exclude it), so the partial unique index `uq_cost_events_telephony_transfer` is what
stops the leg being charged again on each run — and `transfer_recorded` counts real inserts only, or the stat
would hide the dedupe it exists to observe.

**The rule that decides whether an unbilled call is recovered: retry when WE failed to charge; never bill when
WE failed to serve.** A `settlement_failed` call completed normally — the assistant did its job and only the
debit broke — so the revenue is recoverable and is recovered. A call terminalized by the wedged-call reaper
(`call_session.py:_terminalize_wedged_calls`) was cut off because our pod died; its recorded duration is not
trustworthy and the customer did not get the call they asked for, so it stays unbilled and we absorb the
Yandex/telephony/маркировка cost. That asymmetry is deliberate: it puts the cost of our own unreliability on us.

*Why this is written down:* a two-phase settle (price, then debit) existed until `90f05a2` (2026-08-01) and left
a `billed_cost > 0` + no-`CostEvent` window that `reconcile_customer_debits` was built to sweep (`5c877d3`,
2026-07-18). Collapsing the settle into one atomic call made that state unreachable, and the sweep sat dead for
weeks — green in CI, because its tests manufactured a row production could no longer produce. Deleted; this
paragraph is what should have replaced it.

### Phone numbers

Rented from `credit_balance`: setup + first month at attach, then a 30-day recurring charge (`phone_number.py`,
taskiq renewal). If the wallet can't cover a renewal → **suspend** (30-day grace) → revive on top-up, or release to
the pool. Trial workspaces can *claim pooled* numbers but not *buy new* (`phone_number.py`).

### Top-up

`create_topup` (`payment.py`) with `plan_id = None` → the webhook *else* branch credits `credit_balance`
(`payment.py`). Blocked during trial.

### Tariff change (`change_plan`, `payment.py`, `api/billing.py`)

Prorated against the current period, and **symmetric on the wallet**: a downgrade credits `credit_balance`, an
upgrade debits it. There is no server-initiated card charge (card custody was dropped), so an upgrade is paid from
the prepaid wallet — the same money that funds overage and rentals. All plan-change money is computed in **one place**,
`compute_plan_change_quote` (`payment.py`), used by both `change_plan` (to charge) and `POST /billing/change-plan/preview`
(to show the exact amount before the user confirms) — so what the UI shows equals what gets charged.

- **Downgrade** (net credit): the leftover credit lands in `credit_balance`, `plan_id` switches now. Includes an
  **interval** downgrade (yearly→monthly), which also resets the period.
- **Same-interval upgrade** (net charge, same interval): `net_charge` is debited from `credit_balance`, `plan_id`
  switches; the period and spend odometer are kept (an upgrade is not metered spend).
- **Interval upgrade** (monthly→yearly, net charge): bills the **full** new price, and **re-anchors** `billing_anchor_day`
  to today before resetting the period (so a full-price charge buys a full period, not one anchored to the old billing
  day) and zeroes `period_debit_minor`. Enabled because the renewal due-date guard (below) makes the mid-cycle period
  advance safe.
- Any upgrade whose `net_charge` exceeds the wallet is *rejected* with the exact shortfall — the user tops up and
  retries. No new fiscal receipt: the top-up already issued one; the upgrade just draws the wallet.
- Any plan change **clears a pending `cancel_at_period_end`** (like `resume_subscription`) — actively changing plan is
  intent to continue, so a paid upgrade can't be silently cancelled at the reset period end.
- The plan-change **invoice** records the wallet payment like the renewal invoice does: a wallet-funded upgrade adds
  a "Credit applied from balance" line and finalizes with `total = 0` (nothing owed) — it never looks like an unpaid
  bill (`invoice.py:create_plan_change_invoice`).

## What a call actually COSTS us

Revenue is above; this is the other side. Read it before touching pricing, plans, the partner program, or
`tests/manual/sim_unit_economics.py` — every item here has been missed at least once, and the model that
omitted them showed a 70% margin that was never real.

**Per-minute, measured (3-min booking call, ~6.98 ₽/min total):**

| Component | ₽/min | Note |
|---|---|---|
| Yandex realtime audio in | 1.58 | metered over EVERY forwarded frame — silence and assistant speech included |
| Control-plane LLM | 1.85 | ~27% of the call. Fires per transcription increment; **measured 1.70 runs/turn**, not 1 |
| Telephony (outbound RU mobile) | 1.76 | Exolve, VAT incl. Inbound may differ — see unverified below |
| Yandex realtime audio out | 0.59 | metered BEFORE the barge-in discard, so truncated speech is billed |
| Realtime text tokens | 0.54 | |
| Post-call agents | 0.48 | sentiment + outcome + fraud always; reflection + dedup when self-learning is on |
| RAG / TTS / storage | 0.17 | |

**Costs that are NOT per-minute and get forgotten:**

- **Маркировка звонков — 0.30 ₽ per outbound DIAL**, charged on unanswered attempts too. At a 25% answer
  rate that is 1.20 ₽ per connected call. It scales with answer rate, not duration, so it punishes campaigns
  hardest. Not currently in the model.
- **Partner commission — 10 / 20 / 30% of customer spend, LIFETIME** (`services/partner.py`), +10% for 90
  days. This is a cost of revenue and it dwarfs most line items: at a 29.5% gross margin, an integrator-tier
  customer is roughly break-even and a strategist-tier one is deeply negative. Any margin figure that does
  not name a partner tier is a DIRECT-customer figure — say which.
- DID rental 210 ₽/mo + 990 ₽ one-time connection.
- Platform infra (k8s, managed PG/Valkey, S3, LiveKit VM ~1 062 ₽/mo) — amortised per customer.
- Acquiring fees.

**Unverified — do not present these as facts:**

- **Inbound ₽/min.** Exolve publishes none for standard DIDs, which *suggests* it is bundled into the rental.
  8-800 is 3.05 ₽/min. This single unknown is worth ~18 margin points and flips the inbound-is-profitable
  thesis if it turns out to be billed. **One real invoice settles it.**
- Whether Yandex prompt caching actually applies (we pass no `cached_tokens`).
- Chars-per-token, control runs on the TELEPHONY leg (1.70 was measured on `/web-call` with TTS'd audio —
  real 8 kHz PSTN with human hesitation will likely be higher).

**Two traps in our own data:**

- `PHONE_NUMBER_RENTAL` and `CUSTOMER_CALL_CHARGE` `CostEvent` rows store what we CHARGED the customer, not
  vendor spend. Summing `CostEvent` by category to build a P&L subtracts revenue as if it were cost.
- SpeechKit TTS has 14 in-call sites and emits no `CostEvent` at all — real cash out, invisible.

## Known limitations & gotchas (verified)

1. **Paid upgrades are wallet-funded.** Any upgrade (same-interval or monthly→yearly) debits `credit_balance` by
   `net_charge` when it covers the charge, else rejects with the exact shortfall. There is no server-initiated card
   charge, so a short wallet must top up first; the FE shows the exact debit/credit via the preview endpoint before
   confirming. A future card-redirect for the exact delta (pay without pre-funding) is possible but unbuilt (the
   plan-branch's full-price guard at `payment.py` rejects prorated amounts, so it would need a proration-aware
   webhook branch).
2. **Downgrade period-reset landmine.** A *same-interval* downgrade does **not** reset `current_period_start`
   (`payment.py` resets it only when the interval changes). `period_bundle_seconds_used` resets under the exact
   same guard, so seconds already consumed this period count against the smaller new allowance — a downgrader can
   land instantly over-bundle. An *interval* change resets both. Same action, two outcomes.
3. **Spend cap is total-spend, and rentals aren't gated by it.** Rentals debit `period_debit_minor`, so they consume
   the cap and can trip it (blocking calls at zero *call* spend), but `can_workspace_rent_phones` never reads the cap
   (`billing.py`) — so a new rental can still exceed it. To make it fully consistent, gate new number
   purchases on the cap too (rental *renewals* should stay exempt — blocking them suspends an existing number).
4. **Odometer doesn't reset on PAST_DUE.** `period_debit_minor` resets only on a successful period advance, so a
   PAST_DUE sub carries the prior period's spend into its (bounded, ~2-week) dunning window and can hit the cap
   sooner than expected. Minor, because PAST_DUE auto-cancels.
5. **Oferta §6.7 (3-day suspension floor) — met for funded workspaces, not for the zero-balance edge.** The clause:
   suspend for non-payment "не ранее чем через 3 календарных дня" after a debt notice. A notice *is* sent
   (`BILLING_PAST_DUE`, `subscription_renewal.py`), and a PAST_DUE workspace with `credit_balance > 0` keeps
   calling for the whole `[1,3,5,7]`-day ladder (~16 days) — well past the floor. The gap is the **zero-balance**
   case: once renewal fails and status flips to PAST_DUE, the ACTIVE branch stops matching and admission falls to the
   balance check (`billing.py`), which blocks at day 0 — earlier than the promised 3 days. Narrow, but a real
   terms/code divergence for that one path.
6. **Oferta §1.5 (pro-rata cash refund on terms-change termination) is unimplemented.** If a user rejects an Oferta
   change and terminates within 30 days, §1.5 promises the unused paid period back *pro rata*. `cancel_subscription`
   only runs service to period end (no cash refund); `payment.py:record_refund` exists but isn't wired to a
   self-serve pro-rata path. A narrow, support-handled case today — a written promise the code doesn't yet keep.
7. **Renewal due-date guard (shipped).** `process_subscription_renewal` re-checks `is_renewal_due(sub, now)` — the same
   fact the sweep enqueued on, keyed on the shared `RENEWAL_DUE_LEAD` constant (`services/billing.py`) — right after
   the `FOR UPDATE` load, and skips (`not_due`) when the period is not actually near. Because a successful renewal (or
   an interval upgrade) advances `current_period_end` a full period out, a redelivered task or a stale enqueue re-reads
   not-due and skips instead of advancing + debiting a second time. This closed the credit-covered-renewal redelivery
   double-charge (that branch writes no `Payment`, so the Payment-keyed guard alone couldn't catch it) and is what makes
   mid-cycle interval upgrades safe.
