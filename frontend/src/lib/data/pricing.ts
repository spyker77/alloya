/**
 * Pricing tier definitions and ROI calculator business logic.
 *
 * Pure data + functions — no i18n, no UI.  Components resolve
 * tier display names via `pricingTierMessages()` in lookups.ts.
 */

// ─── Tier Definitions ────────────────────────────────────────────────

export type PricingTierKey = 'sprout' | 'tree' | 'oasis';

export interface PricingTier {
	key: PricingTierKey;
	/** Monthly subscription price in kopecks-free ₽ (e.g. 9 900). */
	monthlyPrice: number;
	/** Annual subscription price (10 months, 2 free). */
	yearlyPrice: number;
	/** Minutes bundled into the subscription. */
	includedMinutes: number;
	/** Per-minute rate for usage beyond includedMinutes. */
	overageRate: number;
	/** Whether this tier is highlighted as "popular". */
	popular: boolean;
}

export const PRICING_TIERS: readonly PricingTier[] = [
	{
		key: 'sprout',
		monthlyPrice: 9_900,
		yearlyPrice: 99_000,
		includedMinutes: 1_000,
		overageRate: 12,
		popular: false
	},
	{
		key: 'tree',
		monthlyPrice: 29_900,
		yearlyPrice: 299_000,
		includedMinutes: 3_500,
		overageRate: 10,
		popular: true
	},
	{
		key: 'oasis',
		monthlyPrice: 99_000,
		yearlyPrice: 990_000,
		includedMinutes: 15_000,
		overageRate: 8,
		popular: false
	}
] as const;

// ─── ROI Calculator Constants ────────────────────────────────────────

/** Employee cost model parameters. */
export const ROI = {
	WORKING_DAYS: 22,
	HOURS_PER_DAY: 8,
	EMPLOYEE_HOURLY_RATE: 500,
	/** Productive call hours per person per day (rest is breaks, admin, etc.). */
	PRODUCTIVE_CALL_HOURS: 6
} as const;

/** Slider range & step configuration. */
export const SLIDER = {
	CALLS_MIN: 5,
	CALLS_MAX: 200,
	CALLS_STEP: 5,
	CALLS_DEFAULT: 30,
	DURATION_MIN: 1,
	DURATION_MAX: 15,
	DURATION_STEP: 1,
	DURATION_DEFAULT: 3
} as const;

// ─── Calculation Functions ───────────────────────────────────────────

/** Total minutes consumed per month given daily call volume. */
export function computeMonthlyMinutes(callsPerDay: number, avgDuration: number): number {
	return callsPerDay * avgDuration * ROI.WORKING_DAYS;
}

/** Monthly cost for a single tier at a given volume. */
export function computeTierCost(tier: PricingTier, monthlyMinutes: number, isAnnual: boolean): number {
	const base = isAnnual ? tier.yearlyPrice / 12 : tier.monthlyPrice;
	const overage = Math.max(0, monthlyMinutes - tier.includedMinutes) * tier.overageRate;
	return base + overage;
}

/** Find the cheapest tier for a given volume and return its index + cost. */
export function findBestTier(monthlyMinutes: number, isAnnual: boolean): { index: number; cost: number } {
	let bestIdx = 0;
	let bestCost = Infinity;
	for (let i = 0; i < PRICING_TIERS.length; i++) {
		const cost = computeTierCost(PRICING_TIERS[i], monthlyMinutes, isAnnual);
		if (cost < bestCost) {
			bestCost = cost;
			bestIdx = i;
		}
	}
	return { index: bestIdx, cost: bestCost };
}

/** Monthly cost of employing enough people to handle the call volume. */
export function computeEmployeeCost(callsPerDay: number, avgDuration: number): number {
	const callHoursPerDay = (callsPerDay * avgDuration) / 60;
	const employeesNeeded = Math.max(1, Math.ceil(callHoursPerDay / ROI.PRODUCTIVE_CALL_HOURS));
	return employeesNeeded * ROI.WORKING_DAYS * ROI.HOURS_PER_DAY * ROI.EMPLOYEE_HOURLY_RATE;
}
