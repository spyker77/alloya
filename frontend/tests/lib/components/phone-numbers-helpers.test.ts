import { describe, expect, it } from 'vitest';

import {
	canRetest,
	canSubmitByocForm,
	diagnosticReason,
	isTransitioning,
	minorToMajor,
	sourceLabel,
	statusPresentation,
	validateE164,
	validateSipUri
} from '$lib/components/settings/phone-numbers/helpers';
import { createMockPhoneNumber as phoneFixture } from '../../setup';

// -- statusPresentation -------------------------------------------------- //

describe('statusPresentation', () => {
	it('marks in-flight transitions as animated', () => {
		expect(statusPresentation('provisioning').animated).toBe(true);
		expect(statusPresentation('releasing').animated).toBe(true);
	});

	it('does not animate stable states', () => {
		expect(statusPresentation('active').animated).toBe(false);
		expect(statusPresentation('failed').animated).toBe(false);
		expect(statusPresentation('released').animated).toBe(false);
		expect(statusPresentation('pending').animated).toBe(false);
	});

	it('maps statuses to semantic variants', () => {
		expect(statusPresentation('active').variant).toBe('success');
		expect(statusPresentation('suspended').variant).toBe('warning');
		expect(statusPresentation('failed').variant).toBe('error');
		expect(statusPresentation('released').variant).toBe('outline');
	});
});

// -- isTransitioning ----------------------------------------------------- //

describe('isTransitioning', () => {
	it.each(['provisioning', 'releasing'] as const)('treats %s as in-flight', (s) => {
		expect(isTransitioning(s)).toBe(true);
	});

	it.each(['pending', 'active', 'released', 'failed'] as const)('treats %s as stable', (s) => {
		expect(isTransitioning(s)).toBe(false);
	});
});

// -- canRetest ----------------------------------------------------------- //

describe('canRetest', () => {
	it('allows re-test for active BYOC numbers', () => {
		expect(canRetest(phoneFixture({ status: 'active', source: 'byoc_sip' }))).toBe(true);
	});

	it('allows re-test for failed BYOC numbers (so the customer can re-validate after fix)', () => {
		expect(canRetest(phoneFixture({ status: 'failed', source: 'byoc_sip' }))).toBe(true);
	});

	it('blocks re-test while transitions are in flight', () => {
		expect(canRetest(phoneFixture({ status: 'provisioning' }))).toBe(false);
		expect(canRetest(phoneFixture({ status: 'releasing' }))).toBe(false);
	});

	it('blocks re-test for non-BYOC numbers — there is no trunk to test', () => {
		expect(canRetest(phoneFixture({ source: 'provider_rented' }))).toBe(false);
	});

	it('blocks re-test for PENDING (initial attach not yet resolved)', () => {
		expect(canRetest(phoneFixture({ status: 'pending' }))).toBe(false);
	});
});

// -- diagnosticReason ---------------------------------------------------- //

describe('diagnosticReason', () => {
	it('returns the reason string when present', () => {
		const phone = phoneFixture({
			status: 'failed',
			last_test_result: { succeeded: false, reason: 'SIP 401: Unauthorized' } as never
		});
		expect(diagnosticReason(phone)).toBe('SIP 401: Unauthorized');
	});

	it('returns null when last_test_result is missing', () => {
		expect(diagnosticReason(phoneFixture({ last_test_result: null }))).toBeNull();
	});

	it('returns null when reason is empty string', () => {
		const phone = phoneFixture({
			last_test_result: { succeeded: false, reason: '' } as never
		});
		expect(diagnosticReason(phone)).toBeNull();
	});

	it('returns null when last_test_result is unexpectedly typed', () => {
		// JSONB columns can technically hold anything; defensive null guard.
		const phone = phoneFixture({ last_test_result: 'oops' as never });
		expect(diagnosticReason(phone)).toBeNull();
	});

	it('handles success result (no reason expected)', () => {
		const phone = phoneFixture({
			last_test_result: { succeeded: true, latency_ms: 42 } as never
		});
		expect(diagnosticReason(phone)).toBeNull();
	});
});

// -- sourceLabel --------------------------------------------------------- //

describe('sourceLabel', () => {
	it('labels BYOC SIP', () => {
		const label = sourceLabel('byoc_sip');
		expect(label.short).toMatch(/SIP/i);
		expect(label.full.length).toBeGreaterThan(label.short.length);
	});

	it('labels provider-rented', () => {
		const label = sourceLabel('provider_rented');
		expect(label.full.length).toBeGreaterThan(0);
	});

	it('labels forwarding (future)', () => {
		const label = sourceLabel('byoc_forwarding');
		expect(label.full.length).toBeGreaterThan(0);
	});
});

// -- validateE164 -------------------------------------------------------- //

describe('validateE164', () => {
	it.each([
		['+74951234567', null],
		['+12025551234', null],
		['+375291234567', null],
		['', 'empty'],
		['  ', 'empty'],
		['74951234567', 'malformed'], // missing leading +
		['+04951234567', 'malformed'], // E.164 disallows leading 0 after +
		['+abc1234567', 'malformed'],
		['+1234', 'malformed'], // too short
		['+1234567890123456', 'malformed'] // too long (16 digits)
	])('validateE164(%j) → %s', (input, expected) => {
		expect(validateE164(input)).toBe(expected);
	});
});

// -- validateSipUri ------------------------------------------------------ //

describe('validateSipUri', () => {
	it.each([
		['sip:trunk.mts.ru:5060', null],
		['sips:secure.example.com', null],
		['sip:host.example.com', null],
		['sip:host.example.com:5060', null],
		['', 'empty'],
		['  ', 'empty'],
		['trunk.mts.ru', 'malformed'], // no scheme
		['http://trunk.mts.ru', 'malformed'], // wrong scheme
		['sip:', 'malformed'], // no host
		['sip:trunk.mts.ru:99999999', 'malformed'] // port too long
	])('validateSipUri(%j) → %s', (input, expected) => {
		expect(validateSipUri(input)).toBe(expected);
	});

	it('accepts whitespace around input (trims)', () => {
		expect(validateSipUri('  sip:trunk.mts.ru  ')).toBeNull();
	});
});

// -- canSubmitByocForm --------------------------------------------------- //

describe('canSubmitByocForm', () => {
	const valid = {
		phoneNumber: '+74951234567',
		sipUri: 'sip:trunk.mts.ru:5060',
		username: '',
		password: '',
		requireRegister: true
	};

	it('accepts the minimum-valid IP-ACL form', () => {
		expect(canSubmitByocForm(valid)).toBe(true);
	});

	it('accepts authenticated form when both username and password are set', () => {
		expect(canSubmitByocForm({ ...valid, username: 'u', password: 'p' })).toBe(true);
	});

	it('rejects when only username provided (auth pair must be coherent)', () => {
		expect(canSubmitByocForm({ ...valid, username: 'u', password: '' })).toBe(false);
	});

	it('rejects when only password provided', () => {
		expect(canSubmitByocForm({ ...valid, username: '', password: 'p' })).toBe(false);
	});

	it('rejects when phone number is missing', () => {
		expect(canSubmitByocForm({ ...valid, phoneNumber: '' })).toBe(false);
	});

	it('rejects when phone number is malformed', () => {
		expect(canSubmitByocForm({ ...valid, phoneNumber: 'not-a-number' })).toBe(false);
	});

	it('rejects when SIP URI is missing', () => {
		expect(canSubmitByocForm({ ...valid, sipUri: '' })).toBe(false);
	});

	it('rejects when SIP URI is malformed', () => {
		expect(canSubmitByocForm({ ...valid, sipUri: 'http://wrong' })).toBe(false);
	});
});

// -- minorToMajor -------------------------------------------------------- //

describe('minorToMajor', () => {
	it.each([
		[50000, '500'],
		[0, '0'],
		[100, '1'],
		[49999, '499,99'],
		[50050, '500,50'],
		[99, '0,99']
	])('formats %i kopecks → %s', (kopecks, expected) => {
		expect(minorToMajor(kopecks)).toBe(expected);
	});
});
