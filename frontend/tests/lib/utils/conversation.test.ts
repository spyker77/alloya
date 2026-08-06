import { describe, expect, it } from 'vitest';

import { buildTranscriptRows, groupPositions, resolveEndState, transcriptAction } from '$lib/utils/conversation';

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
		expect(resolveEndState(null, 1006, true, false, 'lost')).toEqual({
			kind: 'disconnected',
			reason: 'lost',
			retryable: true
		});
	});

	it('marks an auth rejection as non-retryable', () => {
		expect(resolveEndState(null, 4001, false, false, 'lost')).toEqual({
			kind: 'disconnected',
			reason: 'lost',
			retryable: false
		});
	});

	it('marks a blocked subscription as non-retryable', () => {
		expect(resolveEndState(null, 4003, false, false, 'lost')).toEqual({
			kind: 'disconnected',
			reason: 'lost',
			retryable: false
		});
	});

	it('stays silent when the user hung up themselves', () => {
		expect(resolveEndState(null, 1000, true, true, 'lost')).toBeNull();
	});

	it('stays silent when a clean close arrives before the session was established', () => {
		expect(resolveEndState(null, 1000, false, false, 'lost')).toBeNull();
	});

	it('reports a rejection that arrives before the session was established', () => {
		expect(resolveEndState(null, 4004, false, false, 'lost')).not.toBeNull();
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

describe('groupPositions', () => {
	const speakers = (list: string[]) => groupPositions(list, (s) => (s === '-' ? null : s));
	const flags = (list: string[]) =>
		speakers(list).map((p) => `${p.isFirstInGroup ? 'F' : '.'}${p.isLastInGroup ? 'L' : '.'}`);

	it('marks a lone message as both first and last', () => {
		expect(flags(['a'])).toEqual(['FL']);
	});

	it('tails only the closing message of a run', () => {
		expect(flags(['a', 'a', 'a'])).toEqual(['F.', '..', '.L']);
	});

	it('alternating speakers are each their own run', () => {
		expect(flags(['a', 'b', 'a'])).toEqual(['FL', 'FL', 'FL']);
	});

	it('a skipped row (null speaker) does NOT break the run', () => {
		// An operator whisper between two assistant turns: still one run, one tail at the end.
		expect(flags(['a', '-', 'a'])).toEqual(['F.', '..', '.L']);
	});

	it('a row reporting its own speaker DOES break the run', () => {
		// A handoff divider: the assistant changed, so the run closes before it and reopens after.
		expect(flags(['a', 'x', 'a'])).toEqual(['FL', 'FL', 'FL']);
	});

	it('a leading or trailing skipped row leaves the real edges intact', () => {
		expect(flags(['-', 'a', 'a', '-'])).toEqual(['..', 'F.', '.L', '..']);
	});

	it('returns an empty list for no rows', () => {
		expect(groupPositions([], () => null)).toEqual([]);
	});
});

describe('buildTranscriptRows', () => {
	const msg = (speaker: string, content: string, sequence: number) => ({
		speaker,
		content,
		sequence,
		created_at: '2026-07-27T10:00:00Z'
	});

	it('splits whispers out as their own row kind', () => {
		const rows = buildTranscriptRows([
			msg('assistant', 'Здравствуйте', 0),
			msg('system', '[WHISPER] короче', 1),
			msg('assistant', 'Записать вас?', 2)
		]);
		expect(rows.map((r) => r.kind)).toEqual(['message', 'whisper', 'message']);
		expect(rows[1]).toMatchObject({ kind: 'whisper', whisperText: 'короче' });
	});

	it('a whisper does not split a run — one tail, on the closing turn', () => {
		const rows = buildTranscriptRows([
			msg('assistant', 'Здравствуйте', 0),
			msg('system', '[WHISPER] короче', 1),
			msg('assistant', 'Записать вас?', 2)
		]);
		const turns = rows.filter((r) => r.kind === 'message');
		expect(turns.map((r) => [r.isFirstInGroup, r.isLastInGroup])).toEqual([
			[true, false],
			[false, true]
		]);
	});

	it('convIndex counts turns only, so it indexes the whisper-free offset arrays', () => {
		const rows = buildTranscriptRows([
			msg('caller', 'Алло', 0),
			msg('system', '[WHISPER] мягче', 1),
			msg('assistant', 'Слушаю', 2),
			msg('caller', 'Записаться', 3)
		]);
		expect(rows.filter((r) => r.kind === 'message').map((r) => r.convIndex)).toEqual([0, 1, 2]);
	});

	it('returns no rows for an empty transcript', () => {
		expect(buildTranscriptRows([])).toEqual([]);
	});
});

describe('buildTranscriptRows — internal events', () => {
	const row = (speaker: string, content: string, sequence: number) => ({
		speaker,
		content,
		sequence,
		created_at: '2026-07-31T10:00:00Z'
	});

	it('surfaces tool calls and system lines as events instead of dropping them', () => {
		const rows = buildTranscriptRows([
			row('caller', 'запишите меня на пятницу', 1),
			row('tool_call', 'yclients_book_appointment {"datetime":"2026-08-01T15:00"}', 2),
			row('system', 'Результат инструмента yclients_book_appointment: Запись подтверждена.', 3),
			row('assistant', 'Записала вас на пятницу в 15:00.', 4)
		]);

		expect(rows.map((r) => r.kind)).toEqual(['message', 'event', 'event', 'message']);
	});

	it('keeps events out of the conversation index so audio sync stays aligned', () => {
		const rows = buildTranscriptRows([
			row('caller', 'привет', 1),
			row('tool_call', 'file_search {"query":"цены"}', 2),
			row('assistant', 'здравствуйте', 3)
		]);

		const conv = rows.filter((r) => r.kind === 'message');
		expect(conv.map((r) => (r as { convIndex: number }).convIndex)).toEqual([0, 1]);
	});

	it('still routes whispers to their own rail, not the event rail', () => {
		const rows = buildTranscriptRows([row('system', '[WHISPER] предложи скидку', 1)]);
		expect(rows[0].kind).toBe('whisper');
	});

	it('treats a handoff marker as an event', () => {
		const rows = buildTranscriptRows([row('system', 'Передано специалисту: Техподдержка', 1)]);
		expect(rows[0]).toMatchObject({ kind: 'event', eventText: 'Передано специалисту: Техподдержка' });
	});
});
