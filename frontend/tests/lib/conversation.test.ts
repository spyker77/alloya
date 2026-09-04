import { describe, expect, it } from 'vitest';

import { MessageKind } from '$lib/constants';
import { resolveTurnPlacement } from '$lib/utils/conversation';

describe('resolveTurnPlacement', () => {
	const read = (row: { speaker: string; content: string; kind?: string }) => row;

	it('drops a verbatim repeat of the last line', () => {
		const rows = [{ speaker: 'caller', content: 'привет' }];
		expect(resolveTurnPlacement(rows, { speaker: 'caller', content: 'привет' }, true, read)).toEqual({
			action: 'drop'
		});
	});

	it('replaces the speaker own open turn even when the other side spoke in between', () => {
		const rows = [
			{ speaker: 'caller', content: 'сколько' },
			{ speaker: 'assistant', content: 'секунду' }
		];

		expect(resolveTurnPlacement(rows, { speaker: 'caller', content: 'сколько стоит' }, true, read)).toEqual({
			action: 'replace',
			index: 0
		});
	});

	it('appends when the flag is not set, however similar the text', () => {
		const rows = [{ speaker: 'caller', content: 'сколько' }];
		expect(resolveTurnPlacement(rows, { speaker: 'caller', content: 'сколько стоит' }, false, read)).toEqual({
			action: 'append'
		});
	});

	it('appends across a handover instead of rewriting what another operator said', () => {
		const rows = [
			{ speaker: 'assistant', content: 'первое', kind: MessageKind.SPEECH },
			{ speaker: 'system', content: 'перевод', kind: MessageKind.HANDOVER },
			{ speaker: 'caller', content: 'да' }
		];

		expect(resolveTurnPlacement(rows, { speaker: 'assistant', content: 'второе' }, true, read)).toEqual({
			action: 'append'
		});
	});

	it('appends when the speaker has no earlier turn at all', () => {
		expect(resolveTurnPlacement([], { speaker: 'caller', content: 'алло' }, true, read)).toEqual({ action: 'append' });
	});
});
