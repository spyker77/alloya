import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';
import * as websiteMessages from '#lib/i18n/messages-website.js';
import * as legalMessages from '#lib/i18n/messages-legal.js';

const SRC = resolve(__dirname, '../src');
const CLIPBOARD_OWNER = 'browser.ts';
const FEEDBACK_OWNER = 'copy-feedback.svelte.ts';
const WEBSITE_MESSAGES = ['messages-website.ts', 'messages-legal.ts']
	.map((name) => readFileSync(resolve(__dirname, '../src/lib/i18n', name), 'utf8'))
	.join('\n');
const KNOWLEDGE_API = readFileSync(resolve(__dirname, '../../backend/src/api/knowledge.py'), 'utf8');

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') || entry.name.endsWith('.ts') ? [path] : [];
	});
}

describe('copy coherence', () => {
	const files = sourceFiles(SRC);

	it('keeps complete website metadata titles in the shared brand format', () => {
		const titles = Object.entries({ ...websiteMessages, ...legalMessages }).filter(
			(entry): entry is [string, () => string] => entry[0].endsWith('_meta_title')
		);

		expect(titles.length).toBeGreaterThan(0);
		for (const [name, message] of titles) {
			expect(message(), name).toMatch(/^\S.* · аллоя$/);
		}
	});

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

	it('does not promise website-link ingestion while knowledge onboarding only accepts file uploads', () => {
		expect(KNOWLEDGE_API).toContain('file: UploadFile');
		expect(WEBSITE_MESSAGES).not.toMatch(/да[её]те ИИ ссылку на ваш сайт/i);
	});

	it('keeps the offer aligned with per-second billing', () => {
		expect(WEBSITE_MESSAGES).toContain('Фактическая длительность учитывается посекундно');
		expect(WEBSITE_MESSAGES).not.toContain('округляется в большую сторону до целой минуты');
	});
});
