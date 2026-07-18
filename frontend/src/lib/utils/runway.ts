import type { SubscriptionWithPlanResponse, TrialSummaryResponse } from '$lib/api/generated';
import { SubscriptionStatus } from '$lib/constants';

// 500 ₽ — the backend BALANCE_LOW email trips at the same number, so the dashboard card, the billing banner and
// the alert all agree on when a balance is "low".
export const LOW_BALANCE_THRESHOLD_MINOR = 50_000;

export interface RunwayInput {
	trial: TrialSummaryResponse | null;
	subscription: SubscriptionWithPlanResponse | null;
	periodSecondsUsed: number;
	monthlyBurnMinor: number;
}

export interface Runway {
	kind: 'trial' | 'plan';
	planName: string;
	planTier: string;
	includedMinutes: number;
	usedMinutes: number;
	remainingMinutes: number;
	remainingPct: number;
	balanceMinor: number;
	overageRateMinor: number;
	periodEnd: string | null;
	bundleExhausted: boolean;
	balanceLow: boolean;
	pastDue: boolean;
	monthlyBurnMinor: number;
	rentalAtRisk: boolean;
}

function remainingPercent(remaining: number, included: number): number {
	if (included <= 0) return 0;
	return Math.max(0, Math.min(100, Math.round((remaining / included) * 100)));
}

// A trial summary only exists while the subscription is TRIALING, so its presence decides the variant.
export function deriveRunway(input: RunwayInput): Runway | null {
	const { trial, subscription, periodSecondsUsed, monthlyBurnMinor } = input;
	const rentalAtRisk = monthlyBurnMinor > 0 && (subscription?.credit_balance ?? 0) < monthlyBurnMinor;

	if (trial) {
		return {
			kind: 'trial',
			planName: trial.plan_name,
			planTier: 'trial',
			includedMinutes: trial.included_minutes,
			usedMinutes: trial.used_minutes,
			remainingMinutes: trial.remaining_minutes,
			remainingPct: remainingPercent(trial.remaining_minutes, trial.included_minutes),
			balanceMinor: subscription?.credit_balance ?? 0,
			overageRateMinor: 0, // trial denies overage outright — a balance cannot extend it
			periodEnd: null,
			bundleExhausted: trial.at_cap,
			balanceLow: false,
			pastDue: false,
			monthlyBurnMinor,
			rentalAtRisk
		};
	}

	if (!subscription) return null;
	if (subscription.status !== SubscriptionStatus.ACTIVE && subscription.status !== SubscriptionStatus.PAST_DUE) {
		return null;
	}

	const plan = subscription.plan;
	const includedMinutes = plan?.included_minutes ?? 0;
	const includedSeconds = includedMinutes * 60;
	// Seconds, not rounded minutes — this is the same boundary the backend admit check uses.
	const bundleExhausted = includedSeconds > 0 && periodSecondsUsed >= includedSeconds;
	const usedMinutes = Math.ceil(periodSecondsUsed / 60);
	const remainingMinutes = Math.max(0, includedMinutes - usedMinutes);
	const balanceMinor = subscription.credit_balance;

	return {
		kind: 'plan',
		planName: plan?.name ?? '',
		planTier: plan?.tier ?? '',
		includedMinutes,
		usedMinutes,
		remainingMinutes,
		remainingPct: remainingPercent(remainingMinutes, includedMinutes),
		balanceMinor,
		overageRateMinor: plan?.price_per_extra_minute ?? 0,
		periodEnd: subscription.current_period_end,
		bundleExhausted,
		// Overage-side risk only: with minutes left and nothing rented, a low balance buys nothing yet.
		balanceLow: bundleExhausted && balanceMinor > 0 && balanceMinor < LOW_BALANCE_THRESHOLD_MINOR,
		pastDue: subscription.status === SubscriptionStatus.PAST_DUE,
		monthlyBurnMinor,
		rentalAtRisk
	};
}
