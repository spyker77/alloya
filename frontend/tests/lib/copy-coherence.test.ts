import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');
const CLIPBOARD_OWNER = 'browser.ts';
const FEEDBACK_OWNER = 'copy-feedback.svelte.ts';

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') || entry.name.endsWith('.ts') ? [path] : [];
	});
}

describe('copy coherence', () => {
	const files = sourceFiles(SRC);

	it('routes every clipboard write through the one helper', () => {
		const offenders = files
			.filter((path) => !path.endsWith(CLIPBOARD_OWNER))
			.filter((path) => /navigator\.clipboard/.test(readFileSync(path, 'utf8')));

		expect(offenders).toEqual([]);
	});

	it('never hand-rolls the copied-confirmation timer — that is what createCopyFeedback is for', () => {
		const offenders = files
			.filter((path) => !path.endsWith(FEEDBACK_OWNER))
			.filter((path) => /COPY_FEEDBACK_DURATION_MS/.test(readFileSync(path, 'utf8')))
			.filter((path) => !path.endsWith('constants.ts'));

		expect(offenders).toEqual([]);
	});

	it('gives every copy site SOME confirmation — a silent click is the failure the toast rule can hide', () => {
		const offenders = files
			.filter((path) => !path.endsWith(FEEDBACK_OWNER))
			.filter((path) => /createCopyFeedback\(/.test(readFileSync(path, 'utf8')))
			.filter((path) => {
				const src = readFileSync(path, 'utf8');
				return !/isCopied\(|copiedKey|CopyButton/.test(src);
			});

		expect(offenders).toEqual([]);
	});

	it('confirms a copy inline, never with a success toast that repeats the button', () => {
		const offenders = files.filter((path) => {
			const src = readFileSync(path, 'utf8');
			if (!/\bcopy(Text|Code|Link|Deeplink|ToClipboard)\b|createCopyFeedback|CopyButton/.test(src)) return false;
			return /toast\.success\([^)]*(copied|Copied|скопирован)/i.test(src);
		});

		expect(offenders).toEqual([]);
	});
});
