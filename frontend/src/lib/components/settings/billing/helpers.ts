import { PaymentProviderEnum } from '#lib/api/generated/index.js';
import type { BillingPlanResponse, PaymentResponse } from '#lib/api/generated/index.js';
import { SubscriptionStatus } from '#lib/constants.js';
import * as m from '#lib/i18n/messages-dashboard.js';
import { formatNumber, formatPriceMinor } from '#lib/utils/format.js';

export function planPriceLabel(plan: BillingPlanResponse): string {
	return `${formatPriceMinor(plan.monthly_price, plan.currency)}${m.settings_permonth()}`;
}

export function planTermsLabel(plan: BillingPlanResponse): string {
	return m.settings_plan_terms({
		minutes: formatNumber(plan.included_minutes),
		rate: formatPriceMinor(plan.price_per_extra_minute, plan.currency)
	});
}

export function paymentPurpose(payment: PaymentResponse): string {
	return payment.plan_id ? m.settings_paymentpurpose_subscription() : m.settings_paymentpurpose_topup();
}

export function paymentAmount(payment: PaymentResponse): number {
	return payment.received_amount ?? payment.amount;
}

export function moneyInputMinor(value: string | number | null | undefined): number | null {
	const text = String(value).trim();
	if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return null;
	const [major, fraction = ''] = text.split('.');
	const amount = Number(major) * 100 + Number(fraction.padEnd(2, '0'));
	return Number.isSafeInteger(amount) ? amount : null;
}

export function paysByWire(provider: string | null | undefined): boolean {
	return provider === PaymentProviderEnum.TBANK_BUSINESS || provider === PaymentProviderEnum.TOCHKA_BUSINESS;
}

export function recoveryActionLabel(status: string | null | undefined): string {
	return status === SubscriptionStatus.CANCELLED ? m.settings_subscribe_again() : m.settings_pay_subscription();
}
