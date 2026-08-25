import type {
	PhoneNumberStatusEnum,
	PhoneNumberSourceEnum,
	PhoneNumberResponse,
	CallSignatureStatusEnum
} from '$lib/api/generated';
import type { BadgeVariant } from '$lib/components/ui/badge';
import type { IconComponent } from '$lib/types';
import { LoaderCircle, ShieldCheck } from 'lucide-svelte';
import { VARIANT_ICONS } from '$lib/components/ui/status-badge';
import { formatNumber } from '$lib/utils';
import * as m from '$lib/i18n/messages-dashboard';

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
			return { variant: 'success', icon: VARIANT_ICONS.success, animated: false };
		case 'provisioning':
			return { variant: 'secondary', icon: LoaderCircle, animated: true };
		case 'suspended':
			return { variant: 'warning', icon: VARIANT_ICONS.warning, animated: false };
		case 'pooled':
		case 'released':
			return { variant: 'outline', icon: VARIANT_ICONS.outline, animated: false };
		case 'failed':
			return { variant: 'error', icon: VARIANT_ICONS.error, animated: false };
		default: {
			const _exhaustive: never = status;
			void _exhaustive;
			return { variant: 'secondary', icon: VARIANT_ICONS.secondary, animated: false };
		}
	}
}

export function isTransitioning(status: PhoneNumberStatusEnum): boolean {
	return status === 'provisioning';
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
			return { short: 'SIP', full: m.settings_phonesource_sip_full() };
		case 'byoc_forwarding':
			return { short: 'Forward', full: m.settings_phonesource_forwarding_full() };
		case 'provider_rented':
			return { short: m.settings_phonesource_cloud_short(), full: m.settings_phonesource_cloud_full() };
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
}

export function canSubmitByocForm(snapshot: ByocFormSnapshot): boolean {
	if (validateE164(snapshot.phoneNumber) !== null) return false;
	if (validateSipUri(snapshot.sipUri) !== null) return false;
	return true;
}

export function minorToMajor(kopecks: number): string {
	const rubles = kopecks / 100;
	const hasFraction = Math.abs(rubles - Math.round(rubles)) > 0.001;
	return formatNumber(rubles, hasFraction ? 2 : 0); // ru-RU grouping: 10890 → "10 890"
}

// "+79001234567" → "+7 900 123-45-67"; passthrough for anything not an 11-digit RU number.
export function formatRuPhone(e164: string): string {
	const d = e164.replace(/\D/g, '');
	if (d.length === 11 && (d[0] === '7' || d[0] === '8')) {
		return `+7 ${d.slice(1, 4)} ${d.slice(4, 7)}-${d.slice(7, 9)}-${d.slice(9, 11)}`;
	}
	return e164;
}

export interface SignaturePresentation {
	variant: BadgeVariant;
	icon: IconComponent;
	animated: boolean;
	label: string;
}

export function signaturePresentation(status: CallSignatureStatusEnum): SignaturePresentation {
	switch (status) {
		case 'active':
			return {
				variant: 'success',
				icon: ShieldCheck,
				animated: false,
				label: m.numbers_signature_status_active()
			};
		case 'pending':
			return {
				variant: 'secondary',
				icon: LoaderCircle,
				animated: true,
				label: m.numbers_signature_status_pending()
			};
		default: {
			const _exhaustive: never = status;
			void _exhaustive;
			return {
				variant: 'secondary',
				icon: VARIANT_ICONS.secondary,
				animated: false,
				label: m.numbers_signature_status_pending()
			};
		}
	}
}

export function originatingRentedNumber(phones: PhoneNumberResponse[]): string | null {
	const candidates = phones
		.filter((p) => p.source === 'provider_rented' && p.status === 'active')
		.sort((a, b) => a.created_at.localeCompare(b.created_at));
	return candidates[0]?.phone_number ?? null;
}
