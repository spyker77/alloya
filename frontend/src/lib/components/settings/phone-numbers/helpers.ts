import type { PhoneNumberStatusEnum, PhoneNumberSourceEnum, PhoneNumberResponse } from '$lib/api/generated';
import type { BadgeVariant } from '$lib/components/ui/badge';
import type { IconComponent } from '$lib/types';
import { Activity, TriangleAlert, CircleCheck, Clock, LoaderCircle, CircleX } from 'lucide-svelte';

const SIP_URI_PATTERN = /^sips?:[A-Za-z0-9._-]+(:\d{1,5})?$/;

const E164_PATTERN = /^\+[1-9]\d{6,14}$/;

export interface StatusPresentation {
	variant: BadgeVariant;
	icon: IconComponent;
	animated: boolean;
}

export function statusPresentation(status: PhoneNumberStatusEnum): StatusPresentation {
	switch (status) {
		case 'active':
			return { variant: 'default', icon: CircleCheck, animated: false };
		case 'pending':
			return { variant: 'secondary', icon: Clock, animated: false };
		case 'provisioning':
			return { variant: 'secondary', icon: LoaderCircle, animated: true };
		case 'suspended':
			return { variant: 'destructive', icon: TriangleAlert, animated: false };
		case 'releasing':
			return { variant: 'secondary', icon: LoaderCircle, animated: true };
		case 'released':
			return { variant: 'outline', icon: CircleX, animated: false };
		case 'failed':
			return { variant: 'destructive', icon: TriangleAlert, animated: false };
		default: {
			// Exhaustiveness guard: TypeScript fails the build if a new status
			// is added without a branch here.
			const _exhaustive: never = status;
			void _exhaustive;
			return { variant: 'secondary', icon: Activity, animated: false };
		}
	}
}

export function isTransitioning(status: PhoneNumberStatusEnum): boolean {
	return status === 'provisioning' || status === 'releasing';
}

export function canRetest(phone: PhoneNumberResponse): boolean {
	if (phone.source !== 'byoc_sip') return false;
	return phone.status === 'active' || phone.status === 'failed';
}

export function diagnosticReason(phone: PhoneNumberResponse): string | null {
	const result = phone.last_test_result;
	if (!result || typeof result !== 'object') return null;
	const reason = (result as Record<string, unknown>).reason;
	return typeof reason === 'string' && reason.length > 0 ? reason : null;
}

export function sourceLabel(source: PhoneNumberSourceEnum): {
	short: string;
	full: string;
} {
	switch (source) {
		case 'byoc_sip':
			return { short: 'SIP', full: 'Свой SIP-транк' };
		case 'byoc_forwarding':
			return { short: 'Forward', full: 'Перенаправление с вашего номера' };
		case 'provider_rented':
			return { short: 'Облако', full: 'Облачный номер' };
		default: {
			const _exhaustive: never = source;
			void _exhaustive;
			return { short: '?', full: '' };
		}
	}
}

export function validateSipUri(uri: string): 'empty' | 'malformed' | null {
	const trimmed = uri.trim();
	if (!trimmed) return 'empty';
	if (!SIP_URI_PATTERN.test(trimmed)) return 'malformed';
	return null;
}

export function validateE164(value: string): 'empty' | 'malformed' | null {
	const trimmed = value.trim();
	if (!trimmed) return 'empty';
	if (!E164_PATTERN.test(trimmed)) return 'malformed';
	return null;
}

export interface ByocFormSnapshot {
	phoneNumber: string;
	sipUri: string;
	username: string;
	password: string;
	requireRegister: boolean;
}

export function canSubmitByocForm(snapshot: ByocFormSnapshot): boolean {
	if (validateE164(snapshot.phoneNumber) !== null) return false;
	if (validateSipUri(snapshot.sipUri) !== null) return false;
	// Auth pair coherence: if user provided one, they must provide both.
	const hasUsername = snapshot.username.trim().length > 0;
	const hasPassword = snapshot.password.length > 0;
	if (hasUsername !== hasPassword) return false;
	return true;
}

export function minorToMajor(kopecks: number): string {
	const rubles = kopecks / 100;
	const hasFraction = Math.abs(rubles - Math.round(rubles)) > 0.001;
	return hasFraction ? rubles.toFixed(2) : String(Math.round(rubles));
}
