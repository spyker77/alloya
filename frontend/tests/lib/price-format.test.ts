import { describe, expect, it } from 'vitest';

import type { BillingPlanResponse } from '$lib/api/generated';
import { monthlyEquivalentLabel, planPriceLabel } from '$lib/components/settings/billing/helpers';
import { BillingInterval } from '$lib/constants';
import { formatPriceMinor, monthlyEquivalentMajor, monthlyEquivalentMinor } from '$lib/utils';

const plain = (value: string) => value.replace(/\s/g, ' ');

const TREE = {
	id: 'plan-tree',
	name: 'Дерево',
	slug: 'tree',
	tier: 'tree',
	monthly_price: 2_990_000,
	yearly_price: 29_880_000,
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

	it('keeps the monthly equivalent of a yearly price exact', () => {
		expect(monthlyEquivalentMajor(99_000)).toBe(8_250);
		expect(monthlyEquivalentMinor(9_900_000)).toBe(825_000);
		expect(plain(formatPriceMinor(monthlyEquivalentMinor(29_880_000), 'RUB'))).toBe('24 900 ₽');
		expect(plain(formatPriceMinor(monthlyEquivalentMinor(29_900_000), 'RUB'))).toBe('24 916,67 ₽');
	});

	it('labels the plan and its monthly equivalent from one formatter', () => {
		expect(plain(planPriceLabel(TREE, BillingInterval.YEARLY))).toBe('298 800 ₽/год');
		expect(plain(planPriceLabel(TREE, BillingInterval.MONTHLY))).toBe('29 900 ₽/мес');
		expect(plain(monthlyEquivalentLabel(TREE))).toBe('В среднем 24 900 ₽/мес при оплате за год');
	});
});
