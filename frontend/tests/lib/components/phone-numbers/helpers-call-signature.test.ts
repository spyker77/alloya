import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { originatingRentedNumber, signaturePresentation } from '#lib/components/phone-numbers/helpers.js';
import * as m from '#lib/i18n/messages-dashboard.js';

describe('signaturePresentation', () => {
	it('reads an active signature as reassurance, not as a pending job', () => {
		const active = signaturePresentation('active');

		expect(active.variant).toBe('success');
		expect(active.animated).toBe(false);
		expect(active.label).not.toBe(signaturePresentation('pending').label);
	});

	it('keeps a signature under operator review visibly in flight', () => {
		const pending = signaturePresentation('pending');

		expect(pending.variant).toBe('secondary');
		expect(pending.animated).toBe(true);
	});

	it('gives every status a non-empty label so the badge never renders blank', () => {
		for (const status of ['active', 'pending'] as const) {
			expect(signaturePresentation(status).label.trim().length).toBeGreaterThan(0);
		}
	});
});

describe('desktop handset preview', () => {
	const source = readFileSync(
		resolve(__dirname, '../../../../src/lib/components/phone-numbers/CallSignatureCard.svelte'),
		'utf8'
	);

	it('states the two hints in different tenses, which is why the pending one carries information', () => {
		expect(m.numbers_signature_preview_hint()).not.toBe(m.numbers_signature_preview_hint_pending());
	});

	it('captions the desktop mock only while pending, so an unbuilt signature never reads as live', () => {
		const desktopColumn = source.slice(source.indexOf('@2xl:flex'), source.indexOf('<Dialog'));

		expect(desktopColumn).toMatch(/\{#if signature\.status === CallSignatureStatus\.PENDING\}[\s\S]*previewHint/);
	});

	it('leaves the handset out of the accessibility tree instead of restating the sibling card', () => {
		const desktopColumn = source.slice(source.indexOf('@2xl:flex'), source.indexOf('<Dialog'));

		expect(desktopColumn).not.toMatch(/sr-only/);
		expect(source).toMatch(/aria-hidden="true"/);
	});
});

describe('originatingRentedNumber', () => {
	const phone = (overrides: Record<string, unknown> = {}) =>
		({
			phone_number: '+79001112233',
			source: 'provider_rented',
			status: 'active',
			created_at: '2026-01-01T00:00:00Z',
			...overrides
		}) as never;

	it('picks the oldest active rented number, matching what the dialer actually uses', () => {
		const numbers = [
			phone({ phone_number: '+79002223344', created_at: '2026-05-01T00:00:00Z' }),
			phone({ phone_number: '+79001112233', created_at: '2026-01-01T00:00:00Z' }),
			phone({ phone_number: '+79003334455', created_at: '2026-09-01T00:00:00Z' })
		];

		expect(originatingRentedNumber(numbers)).toBe('+79001112233');
	});

	it('ignores numbers the dialer would never originate from', () => {
		const numbers = [
			phone({ phone_number: '+79001110000', status: 'suspended', created_at: '2020-01-01T00:00:00Z' }),
			phone({ phone_number: '+79002220000', source: 'byoc_sip', created_at: '2021-01-01T00:00:00Z' }),
			phone({ phone_number: '+79003330000', created_at: '2026-01-01T00:00:00Z' })
		];

		expect(originatingRentedNumber(numbers)).toBe('+79003330000');
	});

	it('returns null when nothing can originate a call', () => {
		expect(originatingRentedNumber([])).toBeNull();
		expect(originatingRentedNumber([phone({ status: 'provisioning' })])).toBeNull();
	});
});
