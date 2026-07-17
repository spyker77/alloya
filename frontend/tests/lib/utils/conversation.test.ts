import { describe, expect, it } from 'vitest';

import { resolveEndState, transcriptAction } from '$lib/utils/conversation';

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

describe('resolveEndState', () => {
	it('treats the assistant hanging up (clean close, no user click) as ended, not a drop', () => {
		expect(resolveEndState(null, 1000, true, false, 'lost')).toEqual({ kind: 'ended' });
	});

	it('never relabels an end the call_ended event already decided', () => {
		expect(resolveEndState({ kind: 'ended' }, 1006, true, false, 'lost')).toEqual({ kind: 'ended' });
	});

	it('reports a genuine drop with its reason', () => {
		expect(resolveEndState(null, 1006, true, false, 'lost')).toEqual({ kind: 'disconnected', reason: 'lost' });
	});

	it('stays silent when the user hung up themselves', () => {
		expect(resolveEndState(null, 1000, true, true, 'lost')).toBeNull();
	});

	it('stays silent when the session never connected', () => {
		expect(resolveEndState(null, 1006, false, false, 'lost')).toBeNull();
	});

	it('cannot produce both banners: the state is one value, so the two branches are mutually exclusive', () => {
		const states = [
			resolveEndState(null, 1000, true, false, 'lost'),
			resolveEndState(null, 1006, true, false, 'lost'),
			resolveEndState(null, 1000, true, true, 'lost')
		];
		for (const s of states) {
			expect([s?.kind === 'ended', s?.kind === 'disconnected'].filter(Boolean).length).toBeLessThanOrEqual(1);
		}
	});
});
