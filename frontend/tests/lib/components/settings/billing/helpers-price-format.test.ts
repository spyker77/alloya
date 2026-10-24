import { describe, expect, it } from 'vitest';

import type { BillingPlanResponse } from '#lib/api/generated/index.js';
import { planPriceLabel } from '#lib/components/settings/billing/helpers.js';
import { formatPriceMinor } from '#lib/utils/index.js';

const plain = (value: string) => value.replace(/\s/g, ' ');

const TREE = {
	id: 'plan-tree',
	name: 'Дерево',
	slug: 'tree',
	tier: 'tree',
	monthly_price: 2_990_000,
	currency: 'RUB',
	included_minutes: 3000,
	price_per_extra_minute: 1100,
	is_active: true
} as unknown as BillingPlanResponse;

describe('plan prices render as prices, not ledger amounts', () => {
	it('drops the kopecks on whole-ruble prices and keeps them otherwise', () => {
		expect(plain(formatPriceMinor(29_880_000, 'RUB'))).toBe('298 800 ₽');
		expect(plain(formatPriceMinor(990, 'RUB'))).toBe('9,90 ₽');
	});

	it('labels the plan from one formatter', () => {
		expect(plain(planPriceLabel(TREE))).toBe('29 900 ₽/мес');
	});
});
