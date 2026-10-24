import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { Speaker, type SpeakerType } from '#lib/constants.js';
import { isConversationMessage, speakerRole } from '#lib/utils/conversation.js';

describe('routes/dashboard/calls/[id]/+page.svelte transcript contract', () => {
	const pagePath = resolve(__dirname, '../../../../../src/routes/dashboard/calls/[id]/+page.svelte');
	const source = readFileSync(pagePath, 'utf8');

	const renderedRoles = new Set(
		Object.values(Speaker)
			.filter((speaker) => isConversationMessage({ speaker: speaker as SpeakerType }))
			.map((speaker) => speakerRole(speaker as SpeakerType))
	);

	const labelledRoles = new Set(
		(source.match(/const SPEAKER_LABEL = \{([^}]*)\}/s)?.[1] ?? '')
			.split(',')
			.map((entry) => entry.split(':')[0].trim())
			.filter(Boolean)
	);

	it('names every speaker the transcript can render', () => {
		expect(labelledRoles).toEqual(renderedRoles);
	});

	it('labels download rows through the shared mapping, not a per-view guess', () => {
		expect(source).toContain('speakerLabel(message.speaker)');
		expect(source).not.toMatch(/speaker === Speaker\.CALLER \?/);
	});

	it('shows the operator in the legend exactly when the call has operator turns', () => {
		expect(source).toContain('{#if hasOperatorTurns}');
		expect(source).toContain('m.calls_speaker_operator()');
		expect(source).toMatch(/hasOperatorTurns = \$derived\(\s*convMessages\.some/);
	});
});
