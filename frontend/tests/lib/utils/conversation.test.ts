import { describe, expect, it } from 'vitest';

import { transcriptAction } from '$lib/utils/conversation';

describe('transcriptAction', () => {
	it('appends the first message (no previous line)', () => {
		expect(transcriptAction(undefined, undefined, 'caller', 'привет')).toBe('append');
	});

	it('replaces the prior partial when the new line extends it (Yandex growing-prefix)', () => {
		expect(transcriptAction('caller', 'привет', 'caller', 'привет я не знаю')).toBe('replace');
	});

	it('skips an exact duplicate of the last line', () => {
		expect(transcriptAction('caller', 'привет', 'caller', 'привет')).toBe('skip');
	});

	it('appends a genuinely new utterance (not a prefix)', () => {
		expect(transcriptAction('caller', 'да', 'caller', 'нет, спасибо')).toBe('append');
	});

	it('appends when the new line is shorter than the last (not an extension)', () => {
		expect(transcriptAction('caller', 'привет я не знаю', 'caller', 'привет')).toBe('append');
	});

	it('never collapses across different speakers', () => {
		expect(transcriptAction('assistant', 'Здравствуйте', 'caller', 'Здравствуйте, помогите')).toBe('append');
	});
});
