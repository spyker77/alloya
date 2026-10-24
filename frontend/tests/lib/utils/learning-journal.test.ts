import { describe, expect, it } from 'vitest';

import { daysBetween, groupByDay } from '#lib/utils/learning-journal.js';

describe('groupByDay', () => {
	it('groups consecutive entries by local calendar day in the order given', () => {
		const groups = groupByDay([
			{ id: 'a', created_at: '2026-09-02T09:21:00Z' },
			{ id: 'b', created_at: '2026-09-02T02:21:00Z' },
			{ id: 'c', created_at: '2026-08-31T23:59:00Z' }
		]);

		expect(groups.map((g) => g.items.map((i) => i.id))).toEqual([['a', 'b'], ['c']]);
		expect(groups[0].date.getTime()).toBeGreaterThan(groups[1].date.getTime());
	});
});

describe('daysBetween', () => {
	it('counts whole calendar days, so late evening yesterday is still yesterday', () => {
		const now = new Date(2026, 8, 2, 0, 5);

		expect(daysBetween(new Date(2026, 8, 2, 0, 1), now)).toBe(0);
		expect(daysBetween(new Date(2026, 8, 1, 23, 59), now)).toBe(1);
		expect(daysBetween(new Date(2026, 7, 20, 12), now)).toBe(13);
	});
});
