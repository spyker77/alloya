import { describe, expect, it } from 'vitest';

import { MessageKind } from '$lib/constants';
import { resolveTurnPlacement } from '$lib/utils/conversation';

describe('resolveTurnPlacement', () => {
	const read = (row: { speaker: string; content: string; kind?: string; sequence?: number }) => row;

	it('orders persisted revisions through microseconds and never downgrades a known revision', () => {
		const known = {
			speaker: 'assistant',
			content: 'Свежий ответ',
			sequence: 4,
			updated_at: '2026-09-10T00:00:00.123500Z'
		};
		for (const updated_at of [
			null,
			undefined,
			'invalid',
			'2026-09-10T00:00:00.123400Z',
			known.updated_at,
			'2026-09-10T03:00:00.123500+03:00'
		]) {
			expect(resolveTurnPlacement([known], { ...known, content: 'Старый ответ', updated_at }, true, read)).toEqual({
				action: 'drop'
			});
		}
		for (const updated_at of [
			'2026-09-10T00:00:00.123501Z',
			'2026-09-10T03:00:00.123501+03:00',
			'2026-09-10T00:00:00.124Z'
		]) {
			expect(resolveTurnPlacement([known], { ...known, updated_at }, true, read)).toEqual({
				action: 'replace',
				index: 0
			});
		}
	});

	it('upgrades legacy revisions even with identical text and still admits distinct unversioned turns', () => {
		const legacy = { speaker: 'assistant', content: 'Да', sequence: 4 };
		const known = { ...legacy, updated_at: '2026-09-10T00:00:00.123500Z' };
		expect(resolveTurnPlacement([legacy], known, true, read)).toEqual({ action: 'replace', index: 0 });
		expect(resolveTurnPlacement([known], { ...legacy, sequence: 7 }, false, read)).toEqual({ action: 'append' });
		expect(resolveTurnPlacement([known], { speaker: 'assistant', content: 'Нет' }, true, read)).toEqual({
			action: 'drop'
		});
		expect(resolveTurnPlacement([legacy], { ...legacy, content: 'Нет' }, true, read)).toEqual({
			action: 'replace',
			index: 0
		});
	});

	it('amends the identified reply across a later assistant and handoff', () => {
		const rows = [
			{ speaker: 'assistant', content: 'Первый ответ', sequence: 7 },
			{ speaker: 'handoff', content: 'Продажи' },
			{ speaker: 'assistant', content: 'Второй ответ', sequence: 9 }
		];
		expect(
			resolveTurnPlacement(rows, { speaker: 'assistant', content: 'Первый ответ…', sequence: 7 }, true, read)
		).toEqual({
			action: 'replace',
			index: 0
		});
	});

	it('keeps separately identified repetitions as separate turns', () => {
		const rows = [{ speaker: 'assistant', content: 'Да', sequence: 0 }];
		expect(resolveTurnPlacement(rows, { speaker: 'assistant', content: 'Да', sequence: 2 }, false, read)).toEqual({
			action: 'append'
		});
		expect(resolveTurnPlacement(rows, { speaker: 'assistant', content: 'Да', sequence: 0 }, false, read)).toEqual({
			action: 'drop'
		});
	});

	it('does not rewrite another speaker under a conflicting sequence', () => {
		const rows = [{ speaker: 'caller', content: 'Вопрос', sequence: 3 }];
		expect(resolveTurnPlacement(rows, { speaker: 'assistant', content: 'Ответ', sequence: 3 }, true, read)).toEqual({
			action: 'drop'
		});
	});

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
