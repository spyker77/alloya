# Billing model

The one spec for how money moves in alloya. Reconstructed from code (July 2026); the file:symbol references
are the source of truth — when they drift, fix the code or this doc, not your memory.

## Mental model

Two independent things, often confused:

- **Subscription** — a recurring *fee* (`plan.monthly_price` / `yearly_price`) that unlocks a **monthly bundle of
  included minutes** for the current usage cycle, including on a yearly tariff. The fee is **not** money you hold;
  it buys a minutes entitlement.
- **`credit_balance`** — a separate **prepaid wallet** (kopecks) you top up. It pays for **overage** (calls past the
  bundle), **phone-number rentals**, *and* **paid-upgrade proration**, from one shared pool.

Calls draw from the bundle first (free), then from the wallet (overage). A tariff purchase never adds to the wallet;
a top-up never touches the subscription. Keep these two mental buckets separate and most confusion disappears.

## Every rouble is written down

`credit_balance` is no longer a number code adjusts wherever it likes. **`apply_balance_delta`
(`services/ledger.py`) is the only function permitted to write it**, and it records a signed
`BalanceEntry` for every move — so a wallet equals the sum of its ledger, and
`reconcile_wallet_ledger_task` re-derives all of them nightly and logs any drift. It also owns
`cycle_debit_minor`: only the reasons in `CAPPED_SPEND_REASONS` (call charge, phone rental and its
refund) move the spend-cap odometer, so subscription fees, top-ups and clawbacks deliberately do not.
A debit larger than the wallet is clamped to zero and the uncovered part is kept as
`shortfall_minor` — money owed is recorded, never silently forgiven.

This exists because the concept had 16 hand-written sites and credits never entered the ledger at
all, which is how a downgrade could mint wallet credit that a later refund never reclaimed. The
invariants are enforced in `backend/tests/billing/` rather than by convention.

## Refunds only reclaim what the payment actually gave

Every applied refund writes a `PaymentRefund` ledger row (the capped delta, deduped on
`(payment_id, provider_refund_id)` with `ON CONFLICT DO NOTHING`, so a provider replaying the webhook is a
no-op enforced by Postgres, not by application bookkeeping). `Payment.refunded_amount` is a DERIVED cache of
that ledger — `refund_cache_matches_the_ledger` (`billing_invariants.py`) reports drift — and partner
commission windows read the rows' own timestamps, which is what stopped a second partial refund from
re-clawing the whole cumulative total every month.

A **top-up** refund claws the wallet back by the refunded amount: that payment put the money there.
A **plan** refund is different — buying a plan never credits the wallet, so a plan refund reclaims at
most the `PLAN_CHANGE_CREDIT` a later downgrade minted out of that charge, computed from the ledger
(`payment_settlement.py:_unclawed_plan_change_credit`, netted against clawbacks already taken so two refunds
cannot reclaim the same credit twice). Without that scope a courtesy refund of a plan charge drained
the customer's unrelated prepaid call money and recorded a shortfall they never owed.

A **full** plan refund additionally cancels the subscription and releases its rented numbers.

## The five moving parts

| Field | What it is | Source | Watch out |
|---|---|---|---|
| `plan.included_minutes` | Free-minute bundle per monthly usage cycle. Usage is read from the `cycle_bundle_seconds_used` counter below. | `models/billing.py`, `billing.py` | Lives on the **plan**, not the subscription → a plan swap changes the allowance for the current cycle. A catalog *price* edit cannot: plan terms are immutable and versioned, so the subscription keeps the row it bought (`plan_catalog.py`). |
| `credit_balance` | Prepaid wallet (kopecks), one shared pool per workspace, DB-guarded `>= 0`. Written **only** via `apply_balance_delta`. | `models/billing.py`, `services/ledger.py` | **Calls, number rentals, and paid upgrades compete for the same money.** No per-purpose split. |
| `cycle_debit_minor` | Spend **odometer** for the USAGE CYCLE (kopecks spent). Only consumer: the spend cap. Moved by `apply_balance_delta` for `CAPPED_SPEND_REASONS` only. | `models/billing.py`, `services/ledger.py` | Resets when the usage cycle rolls, i.e. **monthly on every interval** — so `spend_cap` is a monthly ceiling whether the customer is billed monthly or yearly. Top-ups, subscription fees and refund clawbacks move the wallet but not the odometer — only usage and rentals count toward the cap. |
| `cycle_bundle_seconds_used` | Bundle **odometer** for the USAGE CYCLE (seconds of included time consumed). Incremented at settlement by the seconds a call actually drew from the bundle. | `models/billing.py`, `usage_cycle.py` | Belongs to the usage cycle, NOT the billing period — a yearly subscriber refills monthly like everyone else. A plan change REBASES it by the elapsed share of the bundle delta (see Limitations #2). DB-guarded `>= 0`. |
| `spend_cap` | Optional **monthly total-spend** ceiling. Blocks new calls when `cycle_debit_minor >= spend_cap`. `None` = no cap; minimum 1 kopeck. | `billing.py`, `schemas/billing.py` | It is a **monthly total-spend** cap — rentals count toward it (they debit `cycle_debit_minor`) and new rentals are gated by it (see Limitations #3). |
| Phone rental | Setup + first month at attach, then a calendar-month recurring charge on the number's own anchor day, from `credit_balance`. | `phone_number.py`, taskiq `billing.py` renewal | Draws the shared wallet and the cap odometer; gated by neither the cap nor the bundle — only status + an inline `credit_balance` check. |

## Subscription lifecycle

States: `TRIALING → ACTIVE → PAST_DUE → CANCELLED` (`enums/billing.py`).

- **TRIALING** — created at signup with `credit_balance = 0` (`services/user.py`). Admits calls only while trial
  minutes remain; **never falls through to balance** (`billing.py`). So during trial there is nothing to
  spend the wallet on — which is why **top-up is blocked during trial** (`payment_purchase.py`).
- **TRIALING → ACTIVE** — paying for a tariff. The payment carries a `plan_id`, so the webhook takes the *plan branch*
  (`payment_settlement.py`), which flips the sub in place: `status = ACTIVE`, fresh period, `cycle_debit_minor = 0`. **It does not touch `credit_balance`.** A fresh grant re-anchors `billing_anchor_day` to the day
  paid, so re-subscribing on the 31st bills a full month from the 31st rather than a stub period at full price.
- **ACTIVE → PAST_DUE** — a renewal charge fails. Card renewals retry on the `[1, 3, 5, 7]`-day ladder;
  wire invoices get a 14-day payment window. Each `next_retry_at` is also an explicit promise to keep the
  bundle available through that point, and a promised window may roll the monthly usage cycle normally.
- **PAST_DUE → ACTIVE** — a retry succeeds → period advances, odometer resets (`subscription_renewal.py`).
- **PAST_DUE → CANCELLED** — the DUNNING ladder is exhausted: `dunning_attempts` reaches the schedule length.
  It advances only when the CUSTOMER has not paid — a card decline / `PAYMENT_FAILED` webhook
  (`subscription_state.py:schedule_dunning_retry`) or a wire invoice being issued (`note_unpaid_invoice`).
  Failing that same wire invoice only schedules the next issuance; it does **not** increment again, so the
  four-step ladder means four invoices rather than two. Our own failures walk a SEPARATE ladder:
  `schedule_provider_retry` advances
  `retry_count` when the bank API refused to even issue the invoice, and its exhaustion parks the row PAST_DUE
  for ops — it never cancels, because a T-API outage must not cost a customer their numbers. Both ladders stamp
  `next_retry_at`; without the anchor the row is selected by no sweep at all (the daily one takes ACTIVE only,
  the retry one requires the anchor) and stops billing silently. So PAST_DUE is bounded on **every** rail —
  wire gives up after the invoices went unpaid, not because a counter happened to survive re-issuance.
  Writers outside `subscription_state.py` fail `dunning_progress_mutation_sites` (`tests/billing/_spec.py`).
- **CANCELLED** — blocked entirely (`billing.py`).

### Who charges the card

**Card subscriptions auto-renew from a saved provider token.** The first successful card payment for a
plan stores `subscriptions.provider_token` (an opaque provider reference — never PAN or expiry; the
`drop_card_custody` decision still stands, there is no payment-methods table and no card-management UI).
A top-up never stores a token, so the top-up dialog's "без автоплатежей" promise is literally true, and the
token always belongs to `subscription.payment_provider`.

`process_subscription_renewal` prices the period with `renewal_price` / `renewal_credit_applied`
(`services/billing.py` — the same two helpers the billing overview shows the customer, so the quoted split
cannot drift from the charge), writes a PENDING renewal `Payment`, and **debits the credit immediately**
(`reserve_renewal_credit`, stamped into `provider_data.credit_applied`) inside the same locked transaction —
a promise held as money, not a figure to collect later, so a concurrent call charge can never spend it
between the quote and the settlement. Only then does it charge outside the transaction via
`CardProvider.charge_saved`. A subscription with `next_retry_at` in the future is skipped by every sweep
(`retry_not_due`), so the `[1,3,5,7]`-day ladder is the only scheduler — a declined card is never re-charged
early by the daily due-sweep.

`ChargeOutcome` has three settled meanings and one capability answer:

| Outcome | What we do |
|---|---|
| `APPROVED` | settle: advance the period and write the renewal invoice (credit already debited) |
| `DECLINED` | mark the payment FAILED, refund the reserved credit, walk the `[1,3,5,7]`-day ladder |
| `UNKNOWN` | leave the payment PENDING; preserve the paid bundle under an explicit seven-day entitlement hold while the reconciler resolves it |
| `UNSUPPORTED` | dun without claiming the card was declined (bePaid has no token charges yet) |

**A timeout is never a decline.** Every attempt mints a fresh `Payment` id, which is also the
`X-Request-ID` CloudPayments deduplicates on, so treating an unknown outcome as a decline would let the
next ladder retry charge the card a second time under a new key. UNKNOWN therefore never duns, never
advances the ladder, and never marks the payment FAILED. `entitlement_hold_until/reason` prevents the
unresolved customer from falling into wallet-only overage pricing: while the hold is live they retain the
bundle; if it ever expires unresolved, new calls stop with `billing_blocked_payment_pending` and charge nothing.

**Settlement lives in one primitive.** `services/renewal_settlement.py:settle_renewal_payment` advances the
period and writes the invoice (the credit was already collected at reservation). Both the renewal task and
`_handle_payment_succeeded` call it, so whichever of the two reaches the payment first does the whole job —
a webhook or reconciler that wins the race no longer settles a renewal through the new-subscription
activation branch (which would keep the customer's credit and re-anchor the period). Renewals fully covered
by the wallet — card or wire — go through its sibling `settle_renewal_from_credit`, which also writes the
invoice, so a wire customer renewed from balance still gets the accounting document.

**Every path that fails a PENDING payment refunds its held credit** (`refund_reserved_credit`, idempotent
via a `credit_refunded` stamp): the declined charge in the renewal task, a `PAYMENT_FAILED` webhook, and the
reconciler's 24-hour exhaustion — the wallet is made whole as `RENEWAL_CHARGE_REFUND` in the ledger.

**The renewal idempotency guard only matches renewal payments** (`Payment.plan_id IS NOT NULL`). It used to
match any payment in the period, so a customer who topped up their balance mid-period was never renewed
again, and two payments in one period raised `MultipleResultsFound`.

**A decline inside the paid period does not cut service.** The renewal sweep runs up to `RENEWAL_DUE_LEAD`
(24h) early, so the ladder flips `PAST_DUE` only once `is_paid_through` is false.

Cancellation clears `provider_token`, so a cancelled subscription holds no card.

## Money flows

### Trial → paid tariff

Recurring **subscription activation**, not a wallet top-up. Unlocks `plan.included_minutes` for the new period; adds
nothing to `credit_balance`. To fund the wallet you top up *after* converting (top-up is blocked on trial).

### A call

1. Admission: `resolve_entitlement` (`billing.py`). Admits if trial minutes remain, or (paid) if bundle remains
   **or** `credit_balance > 0`, unless the **spend cap** is hit (`billing.py`).
2. Cost: `calculate_call_billing` (`billing.py`) — bundle minutes are free; overage = `billable_seconds *
   price_per_extra_minute // 60`. Billing reads the **uncapped** bundle so the cap never inflates a call's cost.
3. Settle: `_bill_and_settle` (`handlers/call.py`) → `settle_call_usage` (`services/billing.py`) →
   `apply_balance_delta` (`services/ledger.py`) with `BalanceReasonEnum.CALL_CHARGE`, which moves
   `cycle_debit_minor` because that reason is in `CAPPED_SPEND_REASONS`.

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

Rented from `credit_balance`: setup + first month at attach, then a calendar-month recurring charge on the number's
own anchor day — `services/rental_period.py:schedule_next_rental_charge` is the only writer of `next_charged_at` (`phone_number.py`,
taskiq renewal). If the wallet can't cover a renewal → **suspend** (30-day grace) → revive on top-up, or release to
the pool. Trial workspaces can *claim pooled* numbers but not *buy new* (`phone_number.py`).

### Top-up

`create_topup` (`payment_purchase.py`) with `plan_id = None` → the webhook *else* branch credits `credit_balance`
(`payment_settlement.py`). Blocked during trial.

### Tariff change (`change_plan`, `payment_plan_change.py`, `api/billing.py`)

Prorated against the current period, and **symmetric on the wallet**: a downgrade credits `credit_balance`, an
upgrade debits it. There is no server-initiated card charge (card custody was dropped), so an upgrade is paid from
the prepaid wallet — the same money that funds overage and rentals. All plan-change money is computed in **one place**,
`compute_plan_change_quote` (`payment_plan_change.py`), used by both `change_plan` (to charge) and `POST /billing/change-plan/preview`
(to show the exact amount before the user confirms) — so what the UI shows equals what gets charged.

- **Downgrade** (net credit): the leftover credit lands in `credit_balance`, `plan_id` switches now. Includes an
  **interval** downgrade (yearly→monthly), which also resets the period.
- **Same-interval upgrade** (net charge, same interval): `net_charge` is debited from `credit_balance`, `plan_id`
  switches; the period and spend odometer are kept (an upgrade is not metered spend).
- **Interval upgrade** (monthly→yearly, net charge): bills the **full** new price, and **re-anchors** `billing_anchor_day`
  to today before resetting the period (so a full-price charge buys a full period, not one anchored to the old billing
  day). The usage cycle and its odometers continue — the same calendar month keeps its monthly spend ceiling. Enabled because the renewal due-date guard (below) makes the mid-cycle period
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
- **A negative partner month settles at zero and CARRIES FORWARD** — a clawback larger than the month's
  accrual makes `payable = max(0, gross + carry_in)`; the unpaid remainder rides `carry_in_minor` into the
  next statement (`partner.py:_outstanding_carry`) and reduces it until worked off. We never invoice a
  partner for a negative month. A zero-payable statement is marked PAID with `paid_amount=0` at the close —
  the pay endpoint rejects zero, so it could otherwise never settle. The UI shows payable, with the
  gross − carry breakdown underneath.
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

**Traps in our own data:**

- `PHONE_NUMBER_RENTAL` and `CUSTOMER_CALL_CHARGE` `CostEvent` rows store what we CHARGED the customer, not
  vendor spend. Summing `CostEvent` by category to build a P&L subtracts revenue as if it were cost.
- SpeechKit TTS now emits `SPEECH_SYNTHESIS` `CostEvent`s — every in-call injected line passes through the
  one synthesis seam (`control_plane.py:_cp_play_reengagement`), and voice previews are recorded too
  (`voice_preview.py`). Billing is per started 250-character request (`ai/models.py:synthesis_requests`), so a
  one-word line costs the same as a full request.

## Known limitations & gotchas (verified)

1. **Paid upgrades are wallet-funded.** Any upgrade (same-interval or monthly→yearly) debits `credit_balance` by
   `net_charge` when it covers the charge, else rejects with the exact shortfall. There is no server-initiated card
   charge, so a short wallet must top up first; the FE shows the exact debit/credit via the preview endpoint before
   confirming. A future card-redirect for the exact delta (pay without pre-funding) is possible but unbuilt (the
   plan-branch's full-price guard in `payment_settlement.py` rejects prorated amounts, so it would need a proration-aware
   webhook branch).
2. **Downgrade over-bundle landmine (closed).** A *same-interval* change keeps the period but REBASES
   `cycle_bundle_seconds_used` by the elapsed share of the bundle delta
   (`payment_plan_change.py:elapsed_share_of_bundle_delta`): a mid-period downgrader owes the smaller bundle only
   for the remaining share of the period, and a mid-period upgrader gets the bundle delta only for what is left —
   never a full fresh allowance for money prorated to half. An *interval* change grants a fresh period and resets
   both odometers (`subscription_period.py:grant_period`).
3. **Spend cap is total-spend, and it now gates new rentals — consistently.** Rentals debit
   `cycle_debit_minor`, so they consume the cap and can trip it (blocking calls at zero *call* spend), and
   `can_workspace_rent_phones` (`billing.py`) checks `_spend_cap_exceeded` before a purchase
   (`phone_number.py:rent_phone_number`). Rental *renewals* stay exempt on purpose: blocking one suspends a number the
   customer already owns. An earlier revision of this file said the purchase path ignored the cap; it does not.
4. **PAST_DUE does not freeze the usage cycle.** A retry or unresolved-charge hold is a service promise.
   While that promise is live, `cycle_debit_minor` and `cycle_bundle_seconds_used` roll on the normal monthly
   anchor, so a dunning window that crosses the boundary receives the next cycle's bundle and spend ceiling.
   Without a paid period or explicit promise, an old period never manufactures a refill.
5. **Oferta §6.7 (3-day suspension floor) — MET on every dunning path.** The clause: suspend for
   non-payment "не ранее чем через 3 календарных дня" after a debt notice. The floor is measured from the
   NOTICE, and `_walk_retry_ladder` sends `BILLING_PAST_DUE` on the **first** decline while `is_paid_through`
   is still true — so the notice lands days before the status flips. `BILLING_PAST_DUE` is dispatched from
   four sites: three in `subscription_renewal.py` for the sweep, and `notify_dunning_started`
   (`services/billing_notifications.py`) for the other two, reached from the `PAYMENT_FAILED` webhook
   (`payment_settlement.py`) and from `payment_reconciler.py`. Exactly one notice per entry into PAST_DUE:
   `advance_dunning` (`services/billing.py`) returns a `DunningStep` whose `owes_a_notice` is
   `entered_past_due and retry_scheduled`, and `transition` (`services/subscription_state.py`) returns False
   on a same-status write, so a four-rung ladder cannot send four emails. Simulated over the real `[1,3,5,7]` ladder with
   a declining card and a **zero** wallet: notice on day 0, then each scheduled retry keeps the bundle live;
   suspension/cancellation lands only after the complete ladder (about 16 days). The regression derives its
   horizon from `RETRY_DELAYS_DAYS`, so tuning the ladder cannot silently invalidate the legal-floor check.
6. **Oferta §1.5 (pro-rata cash refund on terms-change termination) is unimplemented — and so is its
   trigger.** §1.5 promises the unused paid period back *pro rata* to a user who rejects an Oferta change
   and terminates within 30 days of being notified. Nothing in the codebase tracks an Oferta version or an
   acceptance date, and nothing sends the §1.4 change notice, so the 30-day clock this clause depends on
   cannot start. `cancel_subscription` runs service to period end with no cash refund;
   `payment_settlement.py:record_refund` exists but is ops-driven, not self-serve. **The exposure is zero
   until we amend the Oferta** — the clause is only reachable by our own action, and §1.4 gives us 30 days
   of advance notice to build the path. Treat it as a precondition of the next Oferta amendment, not as
   live debt: pro-rata amount = `prorate_amount` over the unused period (the same helper plan changes use),
   paid out through `record_refund`.
7. **Renewal due-date guard (shipped).** `process_subscription_renewal` re-checks `is_renewal_due(sub, now)` — the same
   fact the sweep enqueued on, keyed on the shared `RENEWAL_DUE_LEAD` constant (`models/billing.py`) — right after
   the `FOR UPDATE` load, and skips (`not_due`) when the period is not actually near. Because a successful renewal (or
   an interval upgrade) advances `current_period_end` a full period out, a redelivered task or a stale enqueue re-reads
   not-due and skips instead of advancing + debiting a second time. This closed the credit-covered-renewal redelivery
   double-charge (that branch writes no `Payment`, so the Payment-keyed guard alone couldn't catch it) and is what makes
   mid-cycle interval upgrades safe.
