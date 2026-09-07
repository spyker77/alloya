import { PaymentProviderEnum } from '$lib/api/generated';
import type { BillingIntervalEnum, BillingPlanResponse, PaymentResponse } from '$lib/api/generated';
import { BillingInterval, SubscriptionStatus } from '$lib/constants';
import * as m from '$lib/i18n/messages-dashboard';
import { formatPriceMinor, monthlyEquivalentMinor } from '$lib/utils/format';

export function planPeriodPrice(plan: BillingPlanResponse, interval: BillingIntervalEnum): number {
	return interval === BillingInterval.YEARLY ? plan.yearly_price : plan.monthly_price;
}

export function planPriceLabel(plan: BillingPlanResponse, interval: BillingIntervalEnum): string {
	return `${formatPriceMinor(planPeriodPrice(plan, interval), plan.currency)}${interval === BillingInterval.YEARLY ? m.settings_peryear() : m.settings_permonth()}`;
}

export function monthlyEquivalentLabel(plan: BillingPlanResponse): string {
	return m.settings_changeplan_monthly_equivalent({
		amount: formatPriceMinor(monthlyEquivalentMinor(plan.yearly_price), plan.currency)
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
