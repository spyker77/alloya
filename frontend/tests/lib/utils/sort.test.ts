import { describe, expect, it } from 'vitest';

import { applySortDirection, compareNullableNumbers } from '#lib/utils/sort.js';

describe('applySortDirection', () => {
	it('keeps the comparison ascending and mirrors it descending', () => {
		expect(applySortDirection(-1, 'asc')).toBe(-1);
		expect(applySortDirection(-1, 'desc')).toBe(1);
	});
});

describe('compareNullableNumbers', () => {
	it('orders present values by the chosen direction', () => {
		expect(compareNullableNumbers(10, 20, 'asc')).toBeLessThan(0);
		expect(compareNullableNumbers(10, 20, 'desc')).toBeGreaterThan(0);
	});

	it('keeps missing values last in both directions', () => {
		for (const direction of ['asc', 'desc'] as const) {
			expect(compareNullableNumbers(null, 5, direction)).toBeGreaterThan(0);
			expect(compareNullableNumbers(5, null, direction)).toBeLessThan(0);
			expect(compareNullableNumbers(undefined, 5, direction)).toBeGreaterThan(0);
		}
	});

	it('treats two missing values as a tie instead of NaN', () => {
		expect(compareNullableNumbers(null, undefined, 'asc')).toBe(0);
	});

	it('sorts a column of calls with unanswered rows at the bottom', () => {
		const rows = [{ duration: null }, { duration: 30 }, { duration: 5 }];

		const descending = [...rows].sort((a, b) => compareNullableNumbers(a.duration, b.duration, 'desc'));

		expect(descending.map((r) => r.duration)).toEqual([30, 5, null]);
	});
});
