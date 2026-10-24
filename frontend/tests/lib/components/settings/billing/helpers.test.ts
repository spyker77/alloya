import { describe, expect, it } from 'vitest';

import { moneyInputMinor, paysByWire, recoveryActionLabel } from '#lib/components/settings/billing/helpers.js';
import { SubscriptionStatus } from '#lib/constants.js';
import { PaymentProviderEnum } from '#lib/api/generated/index.js';

describe('paysByWire', () => {
	it('recognises both wire rails, mirroring the backend WIRE_PROVIDERS tuple', () => {
		expect(paysByWire(PaymentProviderEnum.TBANK_BUSINESS)).toBe(true);
		expect(paysByWire(PaymentProviderEnum.TOCHKA_BUSINESS)).toBe(true);
	});

	it('sends card and unknown payers to the card checkout', () => {
		expect(paysByWire(PaymentProviderEnum.CLOUDPAYMENTS)).toBe(false);
		expect(paysByWire(null)).toBe(false);
		expect(paysByWire(undefined)).toBe(false);
	});
});

describe('moneyInputMinor', () => {
	it.each([
		['0.01', 1],
		['100.49', 10049],
		['1234.56', 123456],
		['100.1', 10010],
		[100, 10000],
		['0', 0]
	])('converts %s without dropping or inventing fractional units', (value, expected) => {
		expect(moneyInputMinor(value)).toBe(expected);
	});
	it.each(['', '-1', '1.001', '1e3', 'NaN', 'Infinity', '9007199254740991'])(
		'rejects the invalid amount %s',
		(value) => {
			expect(moneyInputMinor(value)).toBeNull();
		}
	);
});

describe('recoveryActionLabel', () => {
	it('names one recovery verb per status so the banner and the plan card cannot disagree', () => {
		const labels = Object.values(SubscriptionStatus).map((status) => recoveryActionLabel(status));
		expect(new Set(labels)).toEqual(new Set(['Оплатить подписку', 'Оформить подписку']));
		expect(recoveryActionLabel(SubscriptionStatus.CANCELLED)).toBe('Оформить подписку');
		expect(recoveryActionLabel(SubscriptionStatus.PAST_DUE)).toBe('Оплатить подписку');
		expect(recoveryActionLabel(null)).toBe('Оплатить подписку');
	});
});
