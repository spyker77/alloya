import { describe, expect, it } from 'vitest';

import { integrationStatusLabel, translateKey, voiceLabel } from '$lib/i18n/lookups';

/**
 * Locks the two rules ``voiceLabel`` enforces:
 *
 *   1. Yandex voices with Cyrillic equivalents render in Cyrillic (a Russian
 *      operator shouldn't parse "Masha" to recognise Маша).
 *   2. OpenAI / unknown voices pass through with capitalised first letter so
 *      a new provider voice added to ``VOICES`` in ``constants.ts`` doesn't
 *      regress to lowercase UI before the lookup table catches up.
 */
describe('voiceLabel', () => {
	it('renders Yandex voices in Cyrillic', () => {
		expect(voiceLabel('masha')).toBe('Маша');
		expect(voiceLabel('dasha')).toBe('Даша');
		expect(voiceLabel('alena')).toBe('Алёна');
		expect(voiceLabel('alexander')).toBe('Александр');
		expect(voiceLabel('filipp')).toBe('Филипп');
	});

	it('case-insensitive for Yandex map lookup', () => {
		expect(voiceLabel('MASHA')).toBe('Маша');
		expect(voiceLabel('Dasha')).toBe('Даша');
	});

	it('capitalises OpenAI voice IDs as brand names', () => {
		expect(voiceLabel('alloy')).toBe('Alloy');
		expect(voiceLabel('cedar')).toBe('Cedar');
		expect(voiceLabel('marin')).toBe('Marin');
		expect(voiceLabel('shimmer')).toBe('Shimmer');
	});

	it('falls back to capitalised form for unknown voices', () => {
		// Simulates a new provider voice added to constants but not yet
		// mapped — UI stays readable instead of showing raw lowercase.
		expect(voiceLabel('novatron')).toBe('Novatron');
	});

	it('handles empty / malformed input without throwing', () => {
		expect(voiceLabel('')).toBe('');
	});
});

/**
 * Representative status-enum lookup. Other status labels (call, payment,
 * subscription, …) follow the same `STATUS_MAP[key]?.() ?? key` pattern,
 * so testing this one pins the contract without restating it for each.
 */
describe('integrationStatusLabel', () => {
	it.each(['active', 'disabled', 'error', 'needs_reauth'])(
		'returns a non-empty translated string for known status %j',
		(status) => {
			const label = integrationStatusLabel(status);
			expect(label).toBeTruthy();
			expect(label).not.toBe(status);
		}
	);

	it('falls back to the raw key for an unknown status', () => {
		expect(integrationStatusLabel('quantum_entangled')).toBe('quantum_entangled');
	});
});

describe('translateKey', () => {
	it('falls back to the raw dot-key when no translation exists', () => {
		// Fallback returns the *raw* input (not the flattened/lowercased form) so a
		// missing-key warning surfaces what the caller actually passed.
		expect(translateKey('this.key.definitely.does.not.exist')).toBe('this.key.definitely.does.not.exist');
		expect(translateKey('Some.Missing.KEY')).toBe('Some.Missing.KEY');
	});
});
