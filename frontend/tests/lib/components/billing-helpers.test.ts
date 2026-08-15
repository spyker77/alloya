import { describe, expect, it } from 'vitest';

import { hasLapsed, needsCheckout, paysByWire } from '$lib/components/settings/billing/helpers';
import { PaymentProviderEnum } from '$lib/api/generated';
import { SubscriptionStatus } from '$lib/constants';

describe('needsCheckout', () => {
	it('sends an active subscription down the change-plan path', () => {
		expect(needsCheckout(SubscriptionStatus.ACTIVE)).toBe(false);
	});

	it('sends a trial to checkout, since there is nothing to prorate against', () => {
		expect(needsCheckout(SubscriptionStatus.TRIALING)).toBe(true);
	});

	it('sends a lapsed customer to checkout — the endpoint change-plan would refuse them', () => {
		expect(needsCheckout(SubscriptionStatus.PAST_DUE)).toBe(true);
		expect(needsCheckout(SubscriptionStatus.CANCELLED)).toBe(true);
	});

	it('treats an unknown or missing status as needing payment rather than offering a change', () => {
		expect(needsCheckout(null)).toBe(true);
		expect(needsCheckout(undefined)).toBe(true);
	});
});

describe('hasLapsed', () => {
	it('names exactly the states a customer cannot leave without paying', () => {
		expect(hasLapsed(SubscriptionStatus.PAST_DUE)).toBe(true);
		expect(hasLapsed(SubscriptionStatus.CANCELLED)).toBe(true);
	});

	it('leaves paying and trialling customers alone', () => {
		expect(hasLapsed(SubscriptionStatus.ACTIVE)).toBe(false);
		expect(hasLapsed(SubscriptionStatus.TRIALING)).toBe(false);
	});

	it('does not treat a missing status as lapsed, so no banner flashes while billing loads', () => {
		expect(hasLapsed(null)).toBe(false);
		expect(hasLapsed(undefined)).toBe(false);
	});
});

describe('the two predicates together', () => {
	it('agree that every lapsed state needs a checkout', () => {
		for (const status of [SubscriptionStatus.PAST_DUE, SubscriptionStatus.CANCELLED]) {
			expect(hasLapsed(status) && needsCheckout(status)).toBe(true);
		}
	});

	it('cover every status the API can report, so a new one cannot slip through unconsidered', () => {
		const decided = Object.values(SubscriptionStatus).map((status) => ({
			status,
			checkout: needsCheckout(status),
			lapsed: hasLapsed(status)
		}));

		expect(decided).toEqual([
			{ status: SubscriptionStatus.TRIALING, checkout: true, lapsed: false },
			{ status: SubscriptionStatus.ACTIVE, checkout: false, lapsed: false },
			{ status: SubscriptionStatus.PAST_DUE, checkout: true, lapsed: true },
			{ status: SubscriptionStatus.CANCELLED, checkout: true, lapsed: true }
		]);
	});
});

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
