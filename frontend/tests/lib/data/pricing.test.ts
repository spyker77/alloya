import { describe, it, expect } from 'vitest';
import {
	PRICING_TIERS,
	ROI,
	SLIDER,
	computeMonthlyMinutes,
	computeTierCost,
	findBestTier,
	computeEmployeeCost
} from '$lib/data/pricing';

// ─── Tier Data Integrity ──────────────────────────────────────────────

describe('PRICING_TIERS', () => {
	it('contains exactly 3 tiers', () => {
		expect(PRICING_TIERS).toHaveLength(3);
	});

	it('has correct tier keys in order', () => {
		expect(PRICING_TIERS.map((t) => t.key)).toEqual(['sprout', 'tree', 'oasis']);
	});

	it('has ascending monthly prices', () => {
		for (let i = 1; i < PRICING_TIERS.length; i++) {
			expect(PRICING_TIERS[i].monthlyPrice).toBeGreaterThan(PRICING_TIERS[i - 1].monthlyPrice);
		}
	});

	it('has ascending yearly prices', () => {
		for (let i = 1; i < PRICING_TIERS.length; i++) {
			expect(PRICING_TIERS[i].yearlyPrice).toBeGreaterThan(PRICING_TIERS[i - 1].yearlyPrice);
		}
	});

	it('has ascending included minutes', () => {
		for (let i = 1; i < PRICING_TIERS.length; i++) {
			expect(PRICING_TIERS[i].includedMinutes).toBeGreaterThan(PRICING_TIERS[i - 1].includedMinutes);
		}
	});

	it('has descending overage rates (higher tiers are cheaper per minute)', () => {
		for (let i = 1; i < PRICING_TIERS.length; i++) {
			expect(PRICING_TIERS[i].overageRate).toBeLessThan(PRICING_TIERS[i - 1].overageRate);
		}
	});

	it('yearly price provides a discount vs 12x monthly', () => {
		for (const tier of PRICING_TIERS) {
			expect(tier.yearlyPrice).toBeLessThan(tier.monthlyPrice * 12);
			expect(tier.yearlyPrice).toBeLessThanOrEqual(tier.monthlyPrice * 10);
		}
	});

	it('marks exactly one tier as popular', () => {
		const popularTiers = PRICING_TIERS.filter((t) => t.popular);
		expect(popularTiers).toHaveLength(1);
		expect(popularTiers[0].key).toBe('tree');
	});

	it('has specific prices for each tier', () => {
		const sprout = PRICING_TIERS[0];
		expect(sprout.monthlyPrice).toBe(9_900);
		expect(sprout.yearlyPrice).toBe(99_000);
		expect(sprout.includedMinutes).toBe(1_000);
		expect(sprout.overageRate).toBe(12);

		const tree = PRICING_TIERS[1];
		expect(tree.monthlyPrice).toBe(29_900);
		expect(tree.yearlyPrice).toBe(298_800);
		expect(tree.includedMinutes).toBe(3_000);
		expect(tree.overageRate).toBe(11);

		const oasis = PRICING_TIERS[2];
		expect(oasis.monthlyPrice).toBe(99_000);
		expect(oasis.yearlyPrice).toBe(990_000);
		expect(oasis.includedMinutes).toBe(10_000);
		expect(oasis.overageRate).toBe(10);
	});
});

// ─── computeMonthlyMinutes ─────────────────────────────────────────

describe('computeMonthlyMinutes', () => {
	it.each([
		[SLIDER.CALLS_DEFAULT, SLIDER.DURATION_DEFAULT, 30 * 3 * 22, 'default sliders'],
		[SLIDER.CALLS_MIN, SLIDER.DURATION_MIN, 5 * 1 * 22, 'min sliders'],
		[SLIDER.CALLS_MAX, SLIDER.DURATION_MAX, 200 * 15 * 22, 'max sliders'],
		[0, 5, 0, '0 calls'],
		[50, 0, 0, '0 duration']
	])('%d calls × %d min → %d (%s)', (calls, dur, expected) => {
		expect(computeMonthlyMinutes(calls, dur)).toBe(expected);
	});

	it('is linear in both dimensions', () => {
		const base = computeMonthlyMinutes(10, 1);
		expect(computeMonthlyMinutes(20, 1)).toBe(base * 2);
		expect(computeMonthlyMinutes(10, 3)).toBe(base * 3);
		expect(computeMonthlyMinutes(20, 3)).toBe(base * 6);
	});
});

// ─── computeTierCost ────────────────────────────────────────────────

describe('computeTierCost', () => {
	const sprout = PRICING_TIERS[0];
	const tree = PRICING_TIERS[1];
	const oasis = PRICING_TIERS[2];

	describe.each([
		['sprout', sprout],
		['tree', tree],
		['oasis', oasis]
	])('%s tier', (_name, tier) => {
		it('base price when within included minutes (monthly)', () => {
			const halfIncluded = Math.floor(tier.includedMinutes / 2);
			expect(computeTierCost(tier, halfIncluded, false)).toBe(tier.monthlyPrice);
		});

		it('base price at exact included limit (monthly)', () => {
			expect(computeTierCost(tier, tier.includedMinutes, false)).toBe(tier.monthlyPrice);
		});

		it('annual is cheaper than monthly at same usage', () => {
			expect(computeTierCost(tier, tier.includedMinutes, true)).toBeLessThan(
				computeTierCost(tier, tier.includedMinutes, false)
			);
		});

		it('overage adds per-minute cost beyond included', () => {
			const overageMinutes = 500;
			const expected = tier.monthlyPrice + overageMinutes * tier.overageRate;
			expect(computeTierCost(tier, tier.includedMinutes + overageMinutes, false)).toBe(expected);
		});
	});

	it('annual base = yearlyPrice / 12', () => {
		expect(computeTierCost(sprout, 500, true)).toBe(sprout.yearlyPrice / 12);
	});

	it('annual overage stacks on top of annual base', () => {
		const annualBase = sprout.yearlyPrice / 12;
		const overage = 200 * sprout.overageRate;
		expect(computeTierCost(sprout, sprout.includedMinutes + 200, true)).toBe(annualBase + overage);
	});

	it.each([0, -500])('no overage for %d minutes', (minutes) => {
		expect(computeTierCost(sprout, minutes, false)).toBe(sprout.monthlyPrice);
	});
});

// ─── findBestTier ───────────────────────────────────────────────────

describe('findBestTier', () => {
	it('recommends Sprout for low volume', () => {
		// 100 minutes/month — well within Sprout's 1,000 included
		const result = findBestTier(100, false);
		expect(result.index).toBe(0);
		expect(result.cost).toBe(PRICING_TIERS[0].monthlyPrice);
	});

	it('recommends the cheapest tier for medium volume', () => {
		// 2,000 min: Sprout = 9,900 + 1,000*12 = 21,900; Tree = 29,900 (within included)
		// Sprout is still cheaper at 2,000 min
		const result = findBestTier(2_000, false);
		const sproutCost = computeTierCost(PRICING_TIERS[0], 2_000, false);
		const treeCost = computeTierCost(PRICING_TIERS[1], 2_000, false);
		// The result should match the minimum
		expect(result.cost).toBe(Math.min(sproutCost, treeCost));
	});

	it('recommends Tree for moderate-high volume', () => {
		// 3,000 min: Sprout = 9,900 + 2,000*12 = 33,900; Tree = 29,900
		const result = findBestTier(3_000, false);
		expect(result.index).toBe(1);
		expect(result.cost).toBe(PRICING_TIERS[1].monthlyPrice);
	});

	it('recommends Oasis for very high volume', () => {
		// 10,000 min: well beyond Tree's included, Oasis = 99,000
		const result = findBestTier(10_000, false);
		expect(result.index).toBe(2);
		expect(result.cost).toBe(PRICING_TIERS[2].monthlyPrice);
	});

	it('respects annual pricing in recommendation', () => {
		// At 100 min: all within included, annual Sprout is cheapest
		const monthly = findBestTier(100, false);
		const annual = findBestTier(100, true);
		expect(annual.cost).toBeLessThan(monthly.cost);
		expect(annual.index).toBe(0);
	});

	it('returns valid index within tier range', () => {
		for (const minutes of [0, 100, 1_000, 5_000, 15_000, 50_000]) {
			const result = findBestTier(minutes, false);
			expect(result.index).toBeGreaterThanOrEqual(0);
			expect(result.index).toBeLessThan(PRICING_TIERS.length);
			expect(result.cost).toBeGreaterThan(0);
		}
	});

	it('cost from findBestTier matches computeTierCost', () => {
		for (const minutes of [100, 1_000, 3_500, 10_000, 20_000]) {
			for (const isAnnual of [true, false]) {
				const result = findBestTier(minutes, isAnnual);
				const directCost = computeTierCost(PRICING_TIERS[result.index], minutes, isAnnual);
				expect(result.cost).toBe(directCost);
			}
		}
	});
});

// ─── computeEmployeeCost ────────────────────────────────────────────

describe('computeEmployeeCost', () => {
	const perEmployee = ROI.WORKING_DAYS * ROI.HOURS_PER_DAY * ROI.EMPLOYEE_HOURLY_RATE;

	it.each([
		[1, 1, 1, 'minimal calls'],
		[0, 5, 1, 'zero calls (min 1 employee)'],
		[SLIDER.CALLS_DEFAULT, SLIDER.DURATION_DEFAULT, 1, 'default sliders (1.5h/day)'],
		[72, 5, 1, 'exact 6h boundary (72×5min = 360min)'],
		[73, 5, 2, 'just above 6h boundary'],
		[200, 15, 9, 'max volume (50h/day → 9 employees)']
	])('%d calls × %d min → %d employee(s) (%s)', (calls, dur, employees) => {
		expect(computeEmployeeCost(calls, dur)).toBe(employees * perEmployee);
	});

	it('employee cost exceeds Alloya cost across entire slider range', () => {
		for (let calls = SLIDER.CALLS_MIN; calls <= SLIDER.CALLS_MAX; calls += 20) {
			for (let dur = SLIDER.DURATION_MIN; dur <= SLIDER.DURATION_MAX; dur += 2) {
				const minutes = computeMonthlyMinutes(calls, dur);
				const employeeCost = computeEmployeeCost(calls, dur);
				const { cost: alloyaCost } = findBestTier(minutes, false);
				expect(employeeCost).toBeGreaterThan(alloyaCost);
			}
		}
	});
});

// ─── Slider Constants ───────────────────────────────────────────────

describe('SLIDER constants', () => {
	it('has valid call range (min < max, positive step)', () => {
		expect(SLIDER.CALLS_MIN).toBeLessThan(SLIDER.CALLS_MAX);
		expect(SLIDER.CALLS_STEP).toBeGreaterThan(0);
		expect(SLIDER.CALLS_DEFAULT).toBeGreaterThanOrEqual(SLIDER.CALLS_MIN);
		expect(SLIDER.CALLS_DEFAULT).toBeLessThanOrEqual(SLIDER.CALLS_MAX);
	});

	it('has valid duration range (min < max, positive step)', () => {
		expect(SLIDER.DURATION_MIN).toBeLessThan(SLIDER.DURATION_MAX);
		expect(SLIDER.DURATION_STEP).toBeGreaterThan(0);
		expect(SLIDER.DURATION_DEFAULT).toBeGreaterThanOrEqual(SLIDER.DURATION_MIN);
		expect(SLIDER.DURATION_DEFAULT).toBeLessThanOrEqual(SLIDER.DURATION_MAX);
	});

	it('call range is evenly divisible by step', () => {
		expect((SLIDER.CALLS_MAX - SLIDER.CALLS_MIN) % SLIDER.CALLS_STEP).toBe(0);
	});

	it('duration range is evenly divisible by step', () => {
		expect((SLIDER.DURATION_MAX - SLIDER.DURATION_MIN) % SLIDER.DURATION_STEP).toBe(0);
	});
});

// ─── ROI Constants ──────────────────────────────────────────────────

describe('ROI constants', () => {
	it('has reasonable working days per month', () => {
		expect(ROI.WORKING_DAYS).toBeGreaterThanOrEqual(20);
		expect(ROI.WORKING_DAYS).toBeLessThanOrEqual(23);
	});

	it('has 8-hour work day', () => {
		expect(ROI.HOURS_PER_DAY).toBe(8);
	});

	it('has productive call hours less than total hours', () => {
		expect(ROI.PRODUCTIVE_CALL_HOURS).toBeLessThan(ROI.HOURS_PER_DAY);
		expect(ROI.PRODUCTIVE_CALL_HOURS).toBeGreaterThan(0);
	});
});
