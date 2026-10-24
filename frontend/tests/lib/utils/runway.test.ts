import { describe, it, expect } from 'vitest';
import type {
	BillingPlanResponse,
	SubscriptionWithPlanResponse,
	TrialSummaryResponse
} from '#lib/api/generated/index.js';
import { deriveRunway, LOW_BALANCE_THRESHOLD_MINOR } from '#lib/utils/index.js';
import { SubscriptionStatus } from '#lib/constants.js';

function makePlan(overrides: Partial<BillingPlanResponse> = {}): BillingPlanResponse {
	return {
		id: 'plan-1',
		name: 'Старт',
		slug: 'start',
		tier: 'start',
		description: null,
		monthly_price: 490000,
		currency: 'RUB',
		included_minutes: 500,
		price_per_extra_minute: 490,
		is_active: true,
		...overrides
	};
}

function makeSubscription(overrides: Partial<SubscriptionWithPlanResponse> = {}): SubscriptionWithPlanResponse {
	return {
		id: 'sub-1',
		status: SubscriptionStatus.ACTIVE,
		payment_provider: 'cloudpayments',
		billing_anchor_day: 1,
		current_period_start: '2026-07-01T00:00:00Z',
		current_period_end: '2026-08-01T00:00:00Z',
		cancel_at_period_end: false,
		cancelled_at: null,
		spend_cap: null,
		credit_balance: 120000,
		plan_id: 'plan-1',
		workspace_id: 'ws-1',
		created_at: '2026-07-01T00:00:00Z',
		updated_at: '2026-07-01T00:00:00Z',
		plan: makePlan(),
		...overrides
	};
}

function makeTrial(overrides: Partial<TrialSummaryResponse> = {}): TrialSummaryResponse {
	return {
		plan_name: 'Пробный период',
		included_minutes: 60,
		used_minutes: 18,
		remaining_minutes: 42,
		at_cap: false,
		...overrides
	};
}

describe('deriveRunway', () => {
	it('returns null with neither a trial nor a subscription', () => {
		expect(
			deriveRunway({
				trial: null,
				subscription: null,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 0
			})
		).toBeNull();
	});

	it('returns null for a subscription that is neither active, past due, nor trialing', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.CANCELLED });
		expect(
			deriveRunway({
				trial: null,
				subscription,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 0
			})
		).toBeNull();
	});

	it('reports the trial straight from the summary', () => {
		const runway = deriveRunway({
			trial: makeTrial(),
			subscription: null,
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 30000,
			monthlyBurnMinor: 0
		});

		expect(runway).toMatchObject({
			kind: 'trial',
			includedMinutes: 60,
			usedMinutes: 18,
			remainingMinutes: 42,
			remainingPct: 70,
			balanceLow: false
		});
	});

	it('denies overage on trial so a balance cannot extend it', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.TRIALING, credit_balance: 500000 });
		const runway = deriveRunway({
			trial: makeTrial(),
			subscription,
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 30000,
			monthlyBurnMinor: 0
		});

		expect(runway?.overageRateMinor).toBe(0);
	});

	it('marks an exhausted trial at cap with an empty bar', () => {
		const trial = makeTrial({ used_minutes: 60, remaining_minutes: 0, at_cap: true });
		const runway = deriveRunway({
			trial,
			subscription: null,
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 30000,
			monthlyBurnMinor: 0
		});

		expect(runway).toMatchObject({ kind: 'trial', bundleAvailable: false, remainingPct: 0 });
	});

	it('prefers the trial when a trialing subscription is also present', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.TRIALING });
		expect(
			deriveRunway({
				trial: makeTrial(),
				subscription,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 0
			})?.kind
		).toBe('trial');
	});

	it('reads remaining bundle minutes from the server entitlement', () => {
		const runway = deriveRunway({
			trial: null,
			subscription: makeSubscription(),
			cycleSecondsUsed: 10_920,
			includedSecondsRemaining: 19080,
			monthlyBurnMinor: 0
		});

		expect(runway).toMatchObject({
			kind: 'plan',
			includedMinutes: 500,
			usedMinutes: 182,
			remainingMinutes: 318,
			bundleAvailable: true
		});
	});

	it('rounds used minutes up, matching how the backend counts them', () => {
		const runway = deriveRunway({
			trial: null,
			subscription: makeSubscription(),
			cycleSecondsUsed: 61,
			includedSecondsRemaining: 29939,
			monthlyBurnMinor: 0
		});

		expect(runway?.usedMinutes).toBe(2);
		expect(runway?.remainingMinutes).toBe(498);
	});

	it('counts a blended cycle against what the cycle granted, not the new plan alone', () => {
		const runway = deriveRunway({
			trial: null,
			subscription: makeSubscription(),
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 204000,
			includedSecondsTotal: 204000,
			monthlyBurnMinor: 0
		});

		expect(runway?.includedMinutes).toBe(3400);
		expect(runway?.remainingMinutes).toBe(3400);
		expect(runway?.remainingPct).toBe(100);
	});

	it('still reports a runway while past due', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.PAST_DUE });
		expect(
			deriveRunway({
				trial: null,
				subscription,
				cycleSecondsUsed: 60,
				includedSecondsRemaining: 29940,
				monthlyBurnMinor: 0
			})?.kind
		).toBe('plan');
	});

	it('preserves promised bundle minutes while past due with an empty wallet', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.PAST_DUE, credit_balance: 0 });
		const runway = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 30000,
			monthlyBurnMinor: 0
		});

		expect(runway?.pastDue).toBe(true);
		expect(runway?.bundleAvailable).toBe(true);
		expect(runway?.remainingMinutes).toBeGreaterThan(0);
	});

	it.each([0, 120000])('does not resurrect an expired bundle from unused counters with wallet %i', (creditBalance) => {
		const runway = deriveRunway({
			trial: null,
			subscription: makeSubscription({ credit_balance: creditBalance }),
			cycleSecondsUsed: 5460,
			includedSecondsRemaining: 0,
			monthlyBurnMinor: 0
		});

		expect(runway).toMatchObject({ remainingMinutes: 0, remainingPct: 0, bundleAvailable: false });
	});

	it.each([SubscriptionStatus.ACTIVE, SubscriptionStatus.PAST_DUE])(
		'keeps server-promised allowance for %s without interpreting the period date',
		(status) => {
			const runway = deriveRunway({
				trial: null,
				subscription: makeSubscription({ status, current_period_end: '2020-01-01T00:00:00Z', credit_balance: 0 }),
				cycleSecondsUsed: 5460,
				includedSecondsRemaining: 6000,
				monthlyBurnMinor: 0
			});

			expect(runway).toMatchObject({ remainingMinutes: 100, remainingPct: 20, bundleAvailable: true });
		}
	);

	it('carries no verdict about whether calls are allowed', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.PAST_DUE, credit_balance: 0 });
		const runway = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 30000,
			monthlyBurnMinor: 0
		});

		expect(runway).not.toHaveProperty('atCap');
		expect(runway).not.toHaveProperty('admits');
		expect(runway).not.toHaveProperty('blocked');
	});

	it('never marks an active subscription past due', () => {
		const subscription = makeSubscription({ credit_balance: 0 });
		expect(
			deriveRunway({
				trial: null,
				subscription,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 0
			})?.pastDue
		).toBe(false);
	});

	it('exhausts the bundle on the seconds boundary, not the rounded minute', () => {
		const subscription = makeSubscription();
		const justUnder = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 29_999,
			includedSecondsRemaining: 1,
			monthlyBurnMinor: 0
		});
		const exactly = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 30_000,
			includedSecondsRemaining: 0,
			monthlyBurnMinor: 0
		});

		expect(justUnder?.bundleAvailable).toBe(true);
		expect(exactly?.bundleAvailable).toBe(false);
	});

	it('is at cap once the bundle is drained and the balance is gone', () => {
		const subscription = makeSubscription({ credit_balance: 0 });
		const runway = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 30_000,
			includedSecondsRemaining: 0,
			monthlyBurnMinor: 0
		});

		expect(runway).toMatchObject({ bundleAvailable: false, remainingMinutes: 0, remainingPct: 0 });
	});

	it('flags a low balance only once the bundle is drained', () => {
		const subscription = makeSubscription({ credit_balance: LOW_BALANCE_THRESHOLD_MINOR - 1 });

		const withBundleLeft = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 60,
			includedSecondsRemaining: 29940,
			monthlyBurnMinor: 0
		});
		const withBundleGone = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 30_000,
			includedSecondsRemaining: 0,
			monthlyBurnMinor: 0
		});

		expect(withBundleLeft?.balanceLow).toBe(false);
		expect(withBundleGone?.balanceLow).toBe(true);
	});

	it('does not call a balance low when it sits on the threshold', () => {
		const subscription = makeSubscription({ credit_balance: LOW_BALANCE_THRESHOLD_MINOR });
		expect(
			deriveRunway({
				trial: null,
				subscription,
				cycleSecondsUsed: 30_000,
				includedSecondsRemaining: 0,
				monthlyBurnMinor: 0
			})?.balanceLow
		).toBe(false);
	});

	it('never divides by zero on a plan with no included minutes', () => {
		const subscription = makeSubscription({ plan: makePlan({ included_minutes: 0 }) });
		const runway = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 600,
			includedSecondsRemaining: 0,
			monthlyBurnMinor: 0
		});

		expect(runway).toMatchObject({ remainingPct: 0, bundleAvailable: false });
	});

	it('clamps an overrun to zero remaining rather than a negative bar', () => {
		const runway = deriveRunway({
			trial: null,
			subscription: makeSubscription(),
			cycleSecondsUsed: 60_000,
			includedSecondsRemaining: 0,
			monthlyBurnMinor: 0
		});

		expect(runway?.remainingMinutes).toBe(0);
		expect(runway?.remainingPct).toBe(0);
	});

	// Rented numbers are suspended when the balance cannot cover the next monthly debit, whatever the minutes.
	it('flags rental risk while the bundle is still full', () => {
		const subscription = makeSubscription({ credit_balance: 0 });
		const runway = deriveRunway({
			trial: null,
			subscription,
			cycleSecondsUsed: 0,
			includedSecondsRemaining: 30000,
			monthlyBurnMinor: 21_000
		});

		expect(runway).toMatchObject({ bundleAvailable: true, balanceLow: false, rentalAtRisk: true });
	});

	it('does not flag rental risk when the balance covers the burn', () => {
		const subscription = makeSubscription({ credit_balance: 21_000 });
		expect(
			deriveRunway({
				trial: null,
				subscription,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 21_000
			})?.rentalAtRisk
		).toBe(false);
	});

	it('does not flag rental risk when nothing is rented', () => {
		const subscription = makeSubscription({ credit_balance: 0 });
		expect(
			deriveRunway({
				trial: null,
				subscription,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 0
			})?.rentalAtRisk
		).toBe(false);
	});

	it('flags rental risk on trial too', () => {
		const subscription = makeSubscription({ status: SubscriptionStatus.TRIALING, credit_balance: 0 });
		expect(
			deriveRunway({
				trial: makeTrial(),
				subscription,
				cycleSecondsUsed: 0,
				includedSecondsRemaining: 30000,
				monthlyBurnMinor: 21_000
			})?.rentalAtRisk
		).toBe(true);
	});

	// 500 ₽ — the backend BALANCE_LOW email trips here too; drifting them apart silently desyncs card and alert.
	it('keeps the low-balance threshold aligned with the backend', () => {
		expect(LOW_BALANCE_THRESHOLD_MINOR).toBe(50_000);
	});
});
