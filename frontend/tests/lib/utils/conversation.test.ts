import { describe, expect, it } from 'vitest';

import { MessageKind, Speaker } from '$lib/constants';

import {
	buildTranscriptRows,
	findActiveMessageIndex,
	groupPositions,
	isConversationMessage,
	isDisplayableMessage,
	ownTurnIndex,
	parseHandover,
	resolveEndState,
	speakerRole,
	stripLegacyWhisperTag,
	transcriptAction
} from '$lib/utils/conversation';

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
	const msg = (speaker: string, content: string, sequence: number, kind: string = MessageKind.SPEECH) => ({
		speaker,
		kind,
		content,
		sequence,
		created_at: '2026-07-27T10:00:00Z'
	});

	it('splits whispers out as their own row kind', () => {
		const rows = buildTranscriptRows([
			msg('assistant', 'Здравствуйте', 0),
			msg('system', 'короче', 1, MessageKind.WHISPER),
			msg('assistant', 'Записать вас?', 2)
		]);
		expect(rows.map((r) => r.kind)).toEqual(['message', 'whisper', 'message']);
		expect(rows[1]).toMatchObject({ kind: 'whisper', whisperText: 'короче' });
	});

	it('a whisper does not split a run — one tail, on the closing turn', () => {
		const rows = buildTranscriptRows([
			msg('assistant', 'Здравствуйте', 0),
			msg('system', 'короче', 1, MessageKind.WHISPER),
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
			msg('system', 'мягче', 1, MessageKind.WHISPER),
			msg('assistant', 'Слушаю', 2),
			msg('caller', 'Записаться', 3)
		]);
		expect(rows.filter((r) => r.kind === 'message').map((r) => r.convIndex)).toEqual([0, 1, 2]);
	});

	it('returns no rows for an empty transcript', () => {
		expect(buildTranscriptRows([])).toEqual([]);
	});
});

describe('buildTranscriptRows — internal lines stay out of the transcript', () => {
	const row = (speaker: string, content: string, sequence: number, kind: string = MessageKind.SPEECH) => ({
		speaker,
		kind,
		content,
		sequence,
		created_at: '2026-07-31T10:00:00Z'
	});

	it('drops tool calls and untagged system lines instead of rendering them to the customer', () => {
		const rows = buildTranscriptRows([
			row('caller', 'запишите меня на пятницу', 1),
			row('tool_call', 'yclients_book_appointment', 2, MessageKind.INTERNAL),
			row('system', 'Результат инструмента', 3, MessageKind.INTERNAL),
			row('system', 'Звонок CA123 завершён', 4, MessageKind.INTERNAL),
			row('assistant', 'Записала вас на пятницу в 15:00.', 5)
		]);

		expect(rows.map((r) => r.kind)).toEqual(['message', 'message']);
	});

	it('never renders a tool call as a chat bubble even if its kind was defaulted', () => {
		const rows = buildTranscriptRows([
			row('tool_call', 'yclients_book {"phone":"+79991234567"}', 1, MessageKind.SPEECH)
		]);

		expect(rows).toEqual([]);
	});

	it('never renders an internal line as a chat bubble, even from an unfiltered caller', () => {
		const rows = buildTranscriptRows([row('system', 'АВАРИЯ: сработала главная страховка', 1, MessageKind.INTERNAL)]);

		expect(rows).toEqual([]);
	});

	it('keeps dropped lines out of the conversation index so audio sync stays aligned', () => {
		const rows = buildTranscriptRows([
			row('caller', 'привет', 1),
			row('tool_call', 'file_search', 2, MessageKind.INTERNAL),
			row('assistant', 'здравствуйте', 3)
		]);

		const conv = rows.filter((r) => r.kind === 'message');
		expect(conv.map((r) => (r as { convIndex: number }).convIndex)).toEqual([0, 1]);
	});

	it('still routes whispers to their own rail', () => {
		const rows = buildTranscriptRows([row('system', 'предложи скидку', 1, MessageKind.WHISPER)]);
		expect(rows[0].kind).toBe('whisper');
	});

	it('routes a tagged teammate handoff to the handover rail', () => {
		const rows = buildTranscriptRows([row('system', 'Техподдержка', 1, MessageKind.HANDOFF)]);
		expect(rows[0]).toEqual({ kind: 'handover', key: 1, variant: 'teammate', target: 'Техподдержка' });
	});
});

describe('findActiveMessageIndex across a transfer', () => {
	const offsets = [
		{ index: 0, offsetSeconds: 5 },
		{ index: 1, offsetSeconds: 20 },
		{ index: 2, offsetSeconds: 70 }
	];

	it('highlights the message being spoken', () => {
		expect(findActiveMessageIndex(offsets, 21)).toBe(1);
	});

	it('keeps highlighting past the handover, where the operator turns now live', () => {
		expect(findActiveMessageIndex(offsets, 75)).toBe(2);
	});

	it('claims no active message before the first one is spoken', () => {
		expect(findActiveMessageIndex(offsets, 1)).toBe(-1);
	});
});

describe('handover messages', () => {
	const handover = { kind: MessageKind.HANDOVER, content: '+79995556677' };
	const whisper = { kind: MessageKind.WHISPER, content: 'говори короче' };
	const internal = { kind: MessageKind.INTERNAL, content: 'Результат инструмента search' };
	const teammate = { kind: MessageKind.HANDOFF, content: 'Техподдержка' };
	const failed = { kind: MessageKind.HANDOVER_FAILED, content: 'Перевод не выполнен' };
	const alarm = { kind: MessageKind.INTERNAL, content: 'АВАРИЯ: сработала главная страховка' };

	it('reads each variant with its target', () => {
		expect(parseHandover(handover)).toEqual({ variant: 'human', target: '+79995556677' });
		expect(parseHandover(teammate)).toEqual({ variant: 'teammate', target: 'Техподдержка' });
		expect(parseHandover(failed)).toEqual({ variant: 'failed', target: 'Перевод не выполнен' });
	});

	it('does not mistake a whisper, an untagged system line or a caller line for a handover', () => {
		expect(parseHandover(whisper)).toBeNull();
		expect(parseHandover(internal)).toBeNull();
		expect(parseHandover({ kind: MessageKind.SPEECH, content: '+79995556677' })).toBeNull();
	});

	it('shows the handover but keeps internal system chatter out of the transcript', () => {
		expect(isDisplayableMessage({ speaker: 'system', ...handover })).toBe(true);
		expect(isDisplayableMessage({ speaker: 'system', ...teammate })).toBe(true);
		expect(isDisplayableMessage({ speaker: 'system', ...failed })).toBe(true);
		expect(isDisplayableMessage({ speaker: 'system', ...whisper })).toBe(true);
		expect(isDisplayableMessage({ speaker: 'caller', kind: MessageKind.SPEECH })).toBe(true);
		expect(isDisplayableMessage({ speaker: 'system', ...internal })).toBe(false);
		expect(isDisplayableMessage({ speaker: 'system', ...alarm })).toBe(false);
	});

	it('builds a handover row that carries the number, not the raw tag', () => {
		const rows = buildTranscriptRows([
			{
				speaker: 'caller',
				kind: MessageKind.SPEECH,
				content: 'соедините с человеком',
				sequence: 0,
				created_at: '2026-08-08T10:00:00Z'
			},
			{ ...handover, speaker: 'system', sequence: 1, created_at: '2026-08-08T10:00:05Z' }
		]);

		expect(rows[1]).toEqual({ kind: 'handover', key: 1, variant: 'human', target: '+79995556677' });
	});
});

describe('stripLegacyWhisperTag', () => {
	it('removes the tag rows written before kind existed still carry', () => {
		expect(stripLegacyWhisperTag('[WHISPER] говори короче')).toBe('говори короче');
	});

	it('leaves a modern whisper untouched', () => {
		expect(stripLegacyWhisperTag('говори короче')).toBe('говори короче');
	});

	it('only strips a leading tag, never one the supervisor typed mid-sentence', () => {
		expect(stripLegacyWhisperTag('скажи [WHISPER] вслух')).toBe('скажи [WHISPER] вслух');
	});
});

describe('the operator half of a transferred call', () => {
	const operatorLine = { speaker: Speaker.OPERATOR, kind: MessageKind.SPEECH, content: 'слушаю вас' };

	it('treats an operator turn as part of the conversation', () => {
		expect(isConversationMessage(operatorLine)).toBe(true);
	});

	it('displays an operator turn', () => {
		expect(isDisplayableMessage(operatorLine)).toBe(true);
	});

	it('gives the operator its own bubble role rather than reusing the assistant', () => {
		expect(speakerRole(Speaker.OPERATOR)).toBe('operator');
		expect(speakerRole(Speaker.CALLER)).toBe('caller');
		expect(speakerRole(Speaker.ASSISTANT)).toBe('assistant');
	});

	it('keeps tool and system rows out of the conversation', () => {
		expect(isConversationMessage({ speaker: Speaker.TOOL_CALL })).toBe(false);
		expect(isConversationMessage({ speaker: Speaker.SYSTEM })).toBe(false);
	});
});

describe('ownTurnIndex — where a replaces_open_turn update lands', () => {
	const speech = (speaker: string, content: string) => ({ speaker, kind: MessageKind.SPEECH, content });

	it("finds the speaker's own last row even when the other leg spoke after it", () => {
		const messages = [speech('caller', 'здравствуйте'), speech('operator', 'слушаю')];
		expect(ownTurnIndex(messages, 'caller')).toBe(0);
		expect(ownTurnIndex(messages, 'operator')).toBe(1);
	});

	it('returns -1 when the speaker has no row yet', () => {
		expect(ownTurnIndex([speech('operator', 'слушаю')], 'caller')).toBe(-1);
		expect(ownTurnIndex([], 'caller')).toBe(-1);
	});

	it('never reaches across the handover divider into the AI half', () => {
		const messages = [
			speech('caller', 'да'),
			{ speaker: 'system', kind: MessageKind.HANDOVER, content: '+79995556677' }
		];
		expect(ownTurnIndex(messages, 'caller')).toBe(-1);
	});
});
