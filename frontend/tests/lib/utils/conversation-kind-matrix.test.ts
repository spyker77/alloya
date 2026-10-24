import { describe, expect, it } from 'vitest';

import { MessageKind, Speaker } from '#lib/constants.js';
import { buildTranscriptRows, isDisplayableMessage, type TranscriptRow } from '#lib/utils/conversation.js';

const message = (kind: string) => ({
	speaker: Speaker.ASSISTANT,
	kind,
	content: kind === MessageKind.WHISPER ? '[WHISPER] тише, клиент раздражён' : 'реплика для матрицы',
	action_outcome:
		kind === MessageKind.ACTION
			? {
					assistant_id: null,
					assistant_name: 'Продажи',
					tool_name: 'lookup',
					outcome: 'read' as const,
					summary: 'Данные получены'
				}
			: null,
	sequence: 1,
	created_at: '2026-08-12T10:00:00Z'
});

const RENDERING_INTENT: Record<string, (rows: TranscriptRow[]) => void> = {
	[MessageKind.ACTION]: (rows) => {
		expect(rows).toHaveLength(1);
		expect(rows[0]).toMatchObject({ kind: 'action', outcome: { outcome: 'read', summary: 'Данные получены' } });
	},
	[MessageKind.SPEECH]: (rows) => {
		expect(rows).toHaveLength(1);
		expect(rows[0].kind).toBe('message');
	},
	[MessageKind.WHISPER]: (rows) => {
		expect(rows).toHaveLength(1);
		expect(rows[0].kind).toBe('whisper');
		expect(rows[0]).toMatchObject({ whisperText: 'тише, клиент раздражён' });
	},
	[MessageKind.HANDOVER]: (rows) => {
		expect(rows).toHaveLength(1);
		expect(rows[0]).toMatchObject({ kind: 'handover', variant: 'human' });
	},
	[MessageKind.HANDOFF]: (rows) => {
		expect(rows).toHaveLength(1);
		expect(rows[0]).toMatchObject({ kind: 'handover', variant: 'teammate' });
	},
	[MessageKind.HANDOVER_FAILED]: (rows) => {
		expect(rows).toHaveLength(1);
		expect(rows[0]).toMatchObject({ kind: 'handover', variant: 'failed' });
	},
	[MessageKind.INTERNAL]: (rows) => {
		expect(rows).toHaveLength(0);
	}
};

describe('MessageKind rendering matrix — every kind has a declared fate in the transcript', () => {
	it('preserves separate interruption state when rebuilding rows from REST', () => {
		const rows = buildTranscriptRows([{ ...message(MessageKind.SPEECH), content: '', interrupted: true }]);
		expect(rows).toHaveLength(1);
		expect(rows[0]).toMatchObject({ kind: 'message', interrupted: true, content: '' });
	});
	it('covers every kind the backend can emit', () => {
		expect(new Set(Object.keys(RENDERING_INTENT))).toEqual(new Set(Object.values(MessageKind)));
	});

	it.each(Object.values(MessageKind))('renders %s exactly as declared', (kind) => {
		const rows = buildTranscriptRows([message(kind)]);
		RENDERING_INTENT[kind](rows);
	});

	it('keeps internal lines out of the conversation regardless of speaker', () => {
		expect(isDisplayableMessage({ speaker: Speaker.ASSISTANT, kind: MessageKind.INTERNAL })).toBe(false);
	});
});
