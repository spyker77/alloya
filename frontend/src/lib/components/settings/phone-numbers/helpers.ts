/**
 * Pure helpers for the Phone Numbers tab.
 *
 * Component logic stays inline in ``PhoneNumbersTab.svelte`` and the BYOC
 * dialog; everything that can be expressed as a pure function lives here so
 * unit tests don't need a Svelte renderer (matches the convention already
 * used in ``$lib/components/assistant-form/helpers``).
 */

import type { PhoneNumberStatusEnum, PhoneNumberSourceEnum, PhoneNumberResponse } from '$lib/api/generated';
import type { BadgeVariant } from '$lib/components/ui/badge';
import type { IconComponent } from '$lib/types';
import { Activity, AlertTriangle, CheckCircle2, Clock, Loader2, XCircle } from 'lucide-svelte';

// Loose SIP-URI shape: ``sip:`` or ``sips:`` followed by host (and optional
// port). Keep the regex permissive — strict validation lives server-side
// where the provider attempts the actual registration. We just want to
// reject obvious typos before a roundtrip.
const SIP_URI_PATTERN = /^sips?:[A-Za-z0-9._-]+(:\d{1,5})?$/;

const E164_PATTERN = /^\+[1-9]\d{6,14}$/;

/**
 * Per-status visual treatment. The mapping is deliberately exhaustive — if a
 * new status is added to the enum, TypeScript will surface it here as a
 * missing branch. The ``animated`` flag tells the badge component to render
 * a spinner glyph for in-flight transitions (PROVISIONING / RELEASING) so
 * the customer sees motion while the manager call is in flight.
 */
export interface StatusPresentation {
	variant: BadgeVariant;
	icon: IconComponent;
	animated: boolean;
}

export function statusPresentation(status: PhoneNumberStatusEnum): StatusPresentation {
	switch (status) {
		case 'active':
			return { variant: 'default', icon: CheckCircle2, animated: false };
		case 'pending':
			return { variant: 'secondary', icon: Clock, animated: false };
		case 'provisioning':
			return { variant: 'secondary', icon: Loader2, animated: true };
		case 'suspended':
			return { variant: 'destructive', icon: AlertTriangle, animated: false };
		case 'releasing':
			return { variant: 'secondary', icon: Loader2, animated: true };
		case 'released':
			return { variant: 'outline', icon: XCircle, animated: false };
		case 'failed':
			return { variant: 'destructive', icon: AlertTriangle, animated: false };
		default: {
			// Exhaustiveness guard: TypeScript fails the build if a new status
			// is added without a branch here.
			const _exhaustive: never = status;
			void _exhaustive;
			return { variant: 'secondary', icon: Activity, animated: false };
		}
	}
}

/**
 * Whether a number's lifecycle is in flight. Used to disable destructive
 * controls (delete, re-test) while a server-side transition is running.
 */
export function isTransitioning(status: PhoneNumberStatusEnum): boolean {
	return status === 'provisioning' || status === 'releasing';
}

/**
 * Whether the row should show a re-test affordance. Only BYOC SIP numbers
 * can be re-tested (provider-rented numbers don't have a customer-side
 * trunk that can drift), and only after the initial attach has resolved
 * (PENDING / PROVISIONING haven't reached a stable state yet).
 */
export function canRetest(phone: PhoneNumberResponse): boolean {
	if (phone.source !== 'byoc_sip') return false;
	return phone.status === 'active' || phone.status === 'failed';
}

/**
 * Extract the human-readable failure reason from a phone row. Used in the
 * row's expanded diagnostic banner for FAILED rows. Returns ``null`` when
 * there's nothing to show — keeps the calling template simple.
 */
export function diagnosticReason(phone: PhoneNumberResponse): string | null {
	const result = phone.last_test_result;
	if (!result || typeof result !== 'object') return null;
	const reason = (result as Record<string, unknown>).reason;
	return typeof reason === 'string' && reason.length > 0 ? reason : null;
}

/**
 * Source icon copy. Used on row chips to visually distinguish a customer's
 * own SIP trunk from a number we provisioned for them.
 */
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

/**
 * Validate a SIP URI before sending to the backend. Returns ``null`` for
 * valid input, an error key for invalid. The key is a translation lookup
 * the form picks up — keeps validation language-free.
 */
export function validateSipUri(uri: string): 'empty' | 'malformed' | null {
	const trimmed = uri.trim();
	if (!trimmed) return 'empty';
	if (!SIP_URI_PATTERN.test(trimmed)) return 'malformed';
	return null;
}

/**
 * Validate an E.164 number. Same return-key contract as ``validateSipUri``.
 */
export function validateE164(value: string): 'empty' | 'malformed' | null {
	const trimmed = value.trim();
	if (!trimmed) return 'empty';
	if (!E164_PATTERN.test(trimmed)) return 'malformed';
	return null;
}

/**
 * Whether the BYOC form is in a submittable state — minimum fields present
 * and locally-validatable. Server-side validation still has the final say.
 */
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

/**
 * Format kopecks as a localised RUB string with no fractional digits when
 * whole. Frontend-side conversion seam — backend stores everything in
 * kopecks; UI never does the math, only the formatting.
 */
export function minorToMajor(kopecks: number): string {
	const rubles = kopecks / 100;
	const hasFraction = Math.abs(rubles - Math.round(rubles)) > 0.001;
	return hasFraction ? rubles.toFixed(2) : String(Math.round(rubles));
}
