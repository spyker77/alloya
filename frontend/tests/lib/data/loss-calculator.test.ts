import { describe, it, expect } from 'vitest';

import { LOSS, MISSED_CALLS_CALCULATOR, computeMonthlyLoss, paybackClients } from '#lib/data/loss-calculator.js';
import { INDUSTRY_VERTICALS } from '#lib/data/industry-verticals.js';

const calculators = [...INDUSTRY_VERTICALS, { slug: 'missed-calls', lossCalc: MISSED_CALLS_CALCULATOR }];

describe('computeMonthlyLoss', () => {
	it('computes the central (high) figure as missed × share × check (all monthly)', () => {
		const { high } = computeMonthlyLoss(60, 2500, 0.55);
		expect(high).toBe(Math.round(60 * 0.55 * 2500));
	});

	it('low end is the conservative band of the high end', () => {
		const { low, high } = computeMonthlyLoss(20, 3500, 0.6);
		expect(low).toBe(Math.round(high * LOSS.BAND_LOW));
		expect(low).toBeLessThan(high);
	});

	it('returns zero on zero missed calls', () => {
		expect(computeMonthlyLoss(0, 5000, 0.5)).toEqual({ low: 0, high: 0 });
	});

	it('returns zero on zero booking share', () => {
		expect(computeMonthlyLoss(50, 5000, 0)).toEqual({ low: 0, high: 0 });
	});

	it('scales linearly with both inputs', () => {
		const base = computeMonthlyLoss(10, 1000, 0.5).high;
		expect(computeMonthlyLoss(20, 1000, 0.5).high).toBe(base * 2);
		expect(computeMonthlyLoss(10, 2000, 0.5).high).toBeCloseTo(base * 2, 0);
	});

	it('rounds to whole rubles', () => {
		const { low, high } = computeMonthlyLoss(7, 1333, 0.55);
		expect(Number.isInteger(low)).toBe(true);
		expect(Number.isInteger(high)).toBe(true);
	});
});

describe('paybackClients', () => {
	it('needs 1 client when the average check covers the plan', () => {
		expect(paybackClients(LOSS.ANCHOR_PRICE)).toBe(1);
		expect(paybackClients(LOSS.ANCHOR_PRICE + 1)).toBe(1);
	});

	it('rounds up partial clients', () => {
		expect(paybackClients(LOSS.ANCHOR_PRICE / 2)).toBe(2); // exactly 2
		expect(paybackClients(2500)).toBe(Math.ceil(LOSS.ANCHOR_PRICE / 2500)); // 4
	});

	it('depends only on avgCheck, never on booking share', () => {
		expect(paybackClients(3000)).toBe(Math.ceil(LOSS.ANCHOR_PRICE / 3000));
	});

	it('guards against zero / negative average check', () => {
		expect(paybackClients(0)).toBe(0);
		expect(paybackClients(-100)).toBe(0);
	});
});

describe('vertical lossCalc config', () => {
	it('every vertical defines a loss calculator', () => {
		for (const v of calculators) {
			expect(v.lossCalc, v.slug).toBeDefined();
		}
	});

	it('slider defaults sit within their own min/max', () => {
		for (const v of calculators) {
			const { missedPerMonth: mpw, avgCheck: ac, bookingShare } = v.lossCalc;
			expect(mpw.default, `${v.slug} missed`).toBeGreaterThanOrEqual(mpw.min);
			expect(mpw.default, `${v.slug} missed`).toBeLessThanOrEqual(mpw.max);
			expect(ac.default, `${v.slug} check`).toBeGreaterThanOrEqual(ac.min);
			expect(ac.default, `${v.slug} check`).toBeLessThanOrEqual(ac.max);
			expect(bookingShare, `${v.slug} share`).toBeGreaterThan(0);
			expect(bookingShare, `${v.slug} share`).toBeLessThanOrEqual(1);
		}
	});

	it('every slider default and endpoint lies on its step grid', () => {
		for (const { slug, lossCalc } of calculators) {
			for (const [name, range] of Object.entries({ missed: lossCalc.missedPerMonth, check: lossCalc.avgCheck })) {
				expect(range.step, `${slug} ${name}`).toBeGreaterThan(0);
				expect((range.default - range.min) % range.step, `${slug} ${name} default`).toBe(0);
				expect((range.max - range.min) % range.step, `${slug} ${name} maximum`).toBe(0);
			}
		}
	});

	it('produces a sane non-zero loss range at every vertical default', () => {
		for (const v of calculators) {
			const { missedPerMonth, avgCheck, bookingShare } = v.lossCalc;
			const { low, high } = computeMonthlyLoss(missedPerMonth.default, avgCheck.default, bookingShare);
			expect(low, v.slug).toBeGreaterThan(0);
			expect(high, v.slug).toBeGreaterThanOrEqual(low);
		}
	});

	it('keeps the full selectable grid finite, ordered and sufficient to cover the tariff in revenue', () => {
		const invalid: string[] = [];
		for (const { slug, lossCalc: cfg } of calculators) {
			for (let check = cfg.avgCheck.min; check <= cfg.avgCheck.max; check += cfg.avgCheck.step) {
				const clients = paybackClients(check);
				for (let missed = cfg.missedPerMonth.min; missed <= cfg.missedPerMonth.max; missed += cfg.missedPerMonth.step) {
					const { low, high } = computeMonthlyLoss(missed, check, cfg.bookingShare);
					if (
						!Number.isSafeInteger(low) ||
						!Number.isSafeInteger(high) ||
						low <= 0 ||
						low > high ||
						clients * check < LOSS.ANCHOR_PRICE ||
						(clients - 1) * check >= LOSS.ANCHOR_PRICE
					) {
						invalid.push(`${slug}: ${missed}, ${check}`);
					}
				}
			}
		}
		expect(invalid).toEqual([]);
	});
});
