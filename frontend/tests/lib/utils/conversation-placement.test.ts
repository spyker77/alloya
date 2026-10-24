import { describe, expect, it } from 'vitest';

import { MessageKind, Speaker, type SpeakerType } from '#lib/constants.js';
import {
	buildTranscriptRows,
	insertBySequence,
	isConversationTurn,
	mergeTranscriptRow,
	resolveTurnPlacement
} from '#lib/utils/conversation.js';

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

type Row = { speaker: string; content: string; sequence: number; interrupted?: boolean; updated_at?: string | null };
const row = (sequence: number, content: string, speaker = 'assistant'): Row => ({ speaker, content, sequence });
const read = (current: Row) => current;
const revise = (text: string) => (current: Row) => ({ ...current, content: text });

describe('insertBySequence', () => {
	it('slots a late turn before every later sequence', () => {
		expect(insertBySequence([row(0, 'a'), row(2, 'c')], row(1, 'b'), (current) => current.sequence)).toEqual([
			row(0, 'a'),
			row(1, 'b'),
			row(2, 'c')
		]);
	});

	it('appends a turn whose sequence is unknown or the largest', () => {
		const rows = [row(0, 'a')];
		expect(
			insertBySequence(rows, row(5, 'b'), (current) => current.sequence).map((current) => current.content)
		).toEqual(['a', 'b']);
		expect(insertBySequence(rows, row(3, 'b'), () => null).map((current) => current.content)).toEqual(['a', 'b']);
	});
});

describe('mergeTranscriptRow', () => {
	it('places a turn published after the reply that interrupted it at its own sequence', () => {
		const rows = mergeTranscriptRow(
			[row(0, 'привет')],
			row(2, 'перебиваю', 'caller'),
			false,
			read,
			row(2, 'перебиваю', 'caller'),
			revise('x')
		);
		const merged = mergeTranscriptRow(rows, row(1, 'ответ'), false, read, row(1, 'ответ'), revise('x'));
		expect(merged.map((current) => current.sequence)).toEqual([0, 1, 2]);
	});

	it('revises the matching row in place and returns the same array when the update changes nothing', () => {
		const rows = [row(0, 'привет'), row(1, 'ответ')];
		expect(
			mergeTranscriptRow(
				rows,
				row(1, 'ответ, дополненный'),
				false,
				read,
				row(1, 'ответ, дополненный'),
				revise('ответ, дополненный')
			)
		).toEqual([row(0, 'привет'), row(1, 'ответ, дополненный')]);
		expect(mergeTranscriptRow(rows, row(1, 'ответ'), false, read, row(1, 'ответ'), revise('ответ'))).toBe(rows);
	});
});

describe('isConversationTurn is exactly what the transcript renders as a spoken bubble', () => {
	const speakers = Object.values(Speaker) as SpeakerType[];
	const kinds = Object.values(MessageKind);

	it.each(speakers.flatMap((speaker) => kinds.map((kind) => [speaker, kind] as const)))('%s %s', (speaker, kind) => {
		const message = {
			speaker,
			kind,
			content: 'реплика',
			sequence: 0,
			created_at: '2026-09-25T10:00:00Z',
			action_outcome:
				kind === MessageKind.ACTION
					? {
							assistant_id: null,
							assistant_name: 'Продажи',
							tool_name: 'lookup',
							outcome: 'read' as const,
							summary: 'Данные получены'
						}
					: null
		};
		const spoken = buildTranscriptRows([message]).filter((current) => current.kind === 'message').length === 1;
		expect(spoken).toBe(isConversationTurn(message));
	});
});
