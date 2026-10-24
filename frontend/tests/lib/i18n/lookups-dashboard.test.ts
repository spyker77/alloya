import { describe, it, expect } from 'vitest';
import { voiceLabel, legalFormLabel, integrationStatusLabel } from '#lib/i18n/lookups-dashboard.js';

describe('voiceLabel', () => {
	it.each([
		['sofia', 'Софья'],
		['vera', 'Вера'],
		['sergey', 'Сергей']
	])('returns Russian label for known Yandex voice %j', (voice, expected) => {
		expect(voiceLabel(voice)).toBe(expected);
	});

	it('is case-insensitive on the lookup key', () => {
		expect(voiceLabel('MARINA')).toBe('Марина');
		expect(voiceLabel('Dasha')).toBe('Даша');
	});

	it('capitalizes unknown voices as a fallback', () => {
		expect(voiceLabel('alloy')).toBe('Alloy');
		expect(voiceLabel('cedar')).toBe('Cedar');
	});

	it('returns empty string for empty input', () => {
		expect(voiceLabel('')).toBe('');
	});
});

describe('legalFormLabel', () => {
	it('returns translated label for known legal form', () => {
		// Translations are loaded from messages; we assert the call doesn't fall through to the raw key.
		const label = legalFormLabel('ru_ip');
		expect(label).not.toBe('ru_ip');
		expect(label.length).toBeGreaterThan(0);
	});

	it('returns raw form string when unknown', () => {
		expect(legalFormLabel('unknown_form')).toBe('unknown_form');
	});
});

describe('integrationStatusLabel', () => {
	it.each(['active', 'disabled', 'error', 'needs_reauth'])(
		'returns a non-raw translated label for known status %j',
		(status) => {
			const label = integrationStatusLabel(status);
			expect(label).not.toBe(status);
			expect(label.length).toBeGreaterThan(0);
		}
	);

	it('returns raw status string when unknown', () => {
		expect(integrationStatusLabel('unknown_status')).toBe('unknown_status');
	});
});
