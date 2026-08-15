import { PaymentProviderEnum } from '$lib/api/generated';
import { SubscriptionStatus } from '$lib/constants';

export function needsCheckout(status: string | null | undefined): boolean {
	return status !== SubscriptionStatus.ACTIVE;
}

export function hasLapsed(status: string | null | undefined): boolean {
	return status === SubscriptionStatus.PAST_DUE || status === SubscriptionStatus.CANCELLED;
}

export function paysByWire(provider: string | null | undefined): boolean {
	return provider === PaymentProviderEnum.TBANK_BUSINESS || provider === PaymentProviderEnum.TOCHKA_BUSINESS;
}
