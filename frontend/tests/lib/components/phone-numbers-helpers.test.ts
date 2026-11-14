import { describe, expect, it } from 'vitest';

import {
	sipAction,
	diagnosticReason,
	isTransitioning,
	formatMinorAsMajor,
	sourceLabel,
	statusPresentation,
	validateE164,
	validateSipUri
} from '#lib/components/phone-numbers/helpers.js';
import { createMockPhoneNumber as phoneFixture } from '../../setup';

// -- statusPresentation -------------------------------------------------- //

describe('statusPresentation', () => {
	it('marks in-flight transitions as animated', () => {
		expect(statusPresentation('provisioning').animated).toBe(true);
	});

	it('does not animate stable states', () => {
		expect(statusPresentation('active').animated).toBe(false);
		expect(statusPresentation('suspended').animated).toBe(false);
		expect(statusPresentation('failed').animated).toBe(false);
		expect(statusPresentation('pooled').animated).toBe(false);
		expect(statusPresentation('released').animated).toBe(false);
	});

	it('maps statuses to semantic variants', () => {
		expect(statusPresentation('active').variant).toBe('success');
		expect(statusPresentation('suspended').variant).toBe('warning');
		expect(statusPresentation('failed').variant).toBe('error');
		expect(statusPresentation('pooled').variant).toBe('outline');
		expect(statusPresentation('released').variant).toBe('outline');
	});
});

// -- isTransitioning ----------------------------------------------------- //

describe('isTransitioning', () => {
	it.each(['provisioning'] as const)('treats %s as in-flight', (s) => {
		expect(isTransitioning(s)).toBe(true);
	});

	it.each(['active', 'suspended', 'pooled', 'released', 'failed'] as const)('treats %s as stable', (s) => {
		expect(isTransitioning(s)).toBe(false);
	});
});

describe('sipAction', () => {
	it('offers diagnosis or recovery according to the last check and connection state', () => {
		const active = phoneFixture({ status: 'active', source: 'byoc_sip' });
		expect(sipAction(active)).toBe('test');
		expect(sipAction({ ...active, last_test_result: { succeeded: true } })).toBe('test');
		expect(sipAction({ ...active, last_test_result: { succeeded: false } })).toBe('reconnect');
		expect(sipAction({ ...active, status: 'failed' })).toBe('reconnect');
		expect(sipAction({ ...active, status: 'provisioning' })).toBeNull();
		expect(sipAction({ ...active, sip_uri: null })).toBeNull();
		expect(sipAction({ ...active, source: 'provider_rented' })).toBeNull();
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
			last_test_result: { succeeded: true } as never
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
		expect(formatMinorAsMajor(kopecks)).toBe(expected);
	});
});
