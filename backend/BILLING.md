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

## The five moving parts

| Field | What it is | Source | Watch out |
|---|---|---|---|
| `plan.included_minutes` | Free-minute bundle per period. No stored counter — usage = sum of `Call.duration` since `current_period_start`. | `models/billing.py:36`, `billing.py:33-46` | Lives on the **plan**, not the subscription → a plan swap changes the allowance retroactively for the current period. |
| `credit_balance` | Prepaid wallet (kopecks), one shared pool per workspace, DB-guarded `>= 0`. | `models/billing.py:70`, `:46` | **Calls, number rentals, and paid upgrades compete for the same money.** No per-purpose split. |
| `period_debit_minor` | Spend **odometer** for the period (kopecks spent). Only consumer: the spend cap. | `models/billing.py:71`, `billing.py:49-50,67-68` | Resets to 0 **only on a successful period advance** (renewal / plan-interval change). Top-ups and downgrade credits raise the wallet but not the odometer; refund clawback lowers the wallet but not the odometer. |
| `spend_cap` | Optional **total-period-spend** ceiling. Blocks new calls when `period_debit_minor >= spend_cap`. `None` = no cap; minimum 1 kopeck. | `billing.py:67-87`, `schemas/billing.py:136-140` | It is a **total-spend** cap — rentals count toward it (they debit `period_debit_minor`). Rentals are not yet *gated* by it (see Limitations). |
| Phone rental | Setup + first month at attach, then 30-day recurring, from `credit_balance`. | `phone_number.py:566`, taskiq `billing.py` renewal | Draws the shared wallet and the cap odometer; gated by neither the cap nor the bundle — only status + an inline `credit_balance` check. |

## Subscription lifecycle

States: `TRIALING → ACTIVE → PAST_DUE → CANCELLED` (`enums/billing.py:21-25`).

- **TRIALING** — created at signup with `credit_balance = 0` (`services/user.py:97-104`). Admits calls only while trial
  minutes remain; **never falls through to balance** (`billing.py:113-131`). So during trial there is nothing to
  spend the wallet on — which is why **top-up is blocked during trial** (`payment.py:526-528`).
- **TRIALING → ACTIVE** — paying for a tariff. The payment carries a `plan_id`, so the webhook takes the *plan branch*
  (`payment.py:999-1006`), which flips the sub in place: `status = ACTIVE`, fresh period, `period_debit_minor = 0`
  (`payment.py:667-674`). **It does not touch `credit_balance`.**
- **ACTIVE → PAST_DUE** — a renewal charge fails. Card renewals retry on the `[1, 3, 5, 7]`-day ladder
  (`subscription_renewal.py:27`); wire renewals get a 14-day grace (`:29`). `is_paid_through` allows a 1-day grace
  past `current_period_end` (`billing.py:53,165-168`).
- **PAST_DUE → ACTIVE** — a retry succeeds → period advances, odometer resets (`subscription_renewal.py:87`).
- **PAST_DUE → CANCELLED** — the retry ladder is exhausted (`subscription_renewal.py:147`). So PAST_DUE is bounded
  (~2 weeks), not an indefinite state.
- **CANCELLED** — blocked entirely (`billing.py:145-152`).

## Money flows

### Trial → paid tariff

Recurring **subscription activation**, not a wallet top-up. Unlocks `plan.included_minutes` for the new period; adds
nothing to `credit_balance`. To fund the wallet you top up *after* converting (top-up is blocked on trial).

### A call

1. Admission: `resolve_entitlement` (`billing.py:71`). Admits if trial minutes remain, or (paid) if bundle remains
   **or** `credit_balance > 0`, unless the **spend cap** is hit (`billing.py:71-87`).
2. Cost: `calculate_call_billing` (`billing.py:171`) — bundle minutes are free; overage = `billable_seconds *
   price_per_extra_minute // 60`. Billing reads the **uncapped** bundle so the cap never inflates a call's cost.
3. Settle: `_bill_and_settle` (`handlers/call.py:965`) → `debit_balance` subtracts the overage from `credit_balance`
   and adds it to `period_debit_minor` (`billing.py:242-243`).

### Phone numbers

Rented from `credit_balance`: setup + first month at attach, then a 30-day recurring charge (`phone_number.py`,
taskiq renewal). If the wallet can't cover a renewal → **suspend** (30-day grace) → revive on top-up, or release to
the pool. Trial workspaces can *claim pooled* numbers but not *buy new* (`phone_number.py:542-543`).

### Top-up

`create_topup` (`payment.py:513`) with `plan_id = None` → the webhook *else* branch credits `credit_balance`
(`payment.py:1019`). Blocked during trial.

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

## Known limitations & gotchas (verified)

1. **Paid upgrades are wallet-funded.** Any upgrade (same-interval or monthly→yearly) debits `credit_balance` by
   `net_charge` when it covers the charge, else rejects with the exact shortfall. There is no server-initiated card
   charge, so a short wallet must top up first; the FE shows the exact debit/credit via the preview endpoint before
   confirming. A future card-redirect for the exact delta (pay without pre-funding) is possible but unbuilt (the
   plan-branch's full-price guard at `payment.py` rejects prorated amounts, so it would need a proration-aware
   webhook branch).
2. **Downgrade period-reset landmine.** A *same-interval* downgrade does **not** reset `current_period_start`
   (`payment.py:818-822` resets it only when the interval changes). Because bundle usage is summed since
   `current_period_start`, calls already made this period count against the smaller new allowance — a downgrader can
   land instantly over-bundle. An *interval* change resets the window. Same action, two outcomes.
3. **Spend cap is total-spend, and rentals aren't gated by it.** Rentals debit `period_debit_minor`, so they consume
   the cap and can trip it (blocking calls at zero *call* spend), but `can_workspace_rent_phones` never reads the cap
   (`billing.py:346-356`) — so a new rental can still exceed it. To make it fully consistent, gate new number
   purchases on the cap too (rental *renewals* should stay exempt — blocking them suspends an existing number).
4. **Odometer doesn't reset on PAST_DUE.** `period_debit_minor` resets only on a successful period advance, so a
   PAST_DUE sub carries the prior period's spend into its (bounded, ~2-week) dunning window and can hit the cap
   sooner than expected. Minor, because PAST_DUE auto-cancels.
5. **Oferta §6.7 (3-day suspension floor) — met for funded workspaces, not for the zero-balance edge.** The clause:
   suspend for non-payment "не ранее чем через 3 календарных дня" after a debt notice. A notice *is* sent
   (`BILLING_PAST_DUE`, `subscription_renewal.py:116`), and a PAST_DUE workspace with `credit_balance > 0` keeps
   calling for the whole `[1,3,5,7]`-day ladder (~16 days) — well past the floor. The gap is the **zero-balance**
   case: once renewal fails and status flips to PAST_DUE, the ACTIVE branch stops matching and admission falls to the
   balance check (`billing.py:154-162`), which blocks at day 0 — earlier than the promised 3 days. Narrow, but a real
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
