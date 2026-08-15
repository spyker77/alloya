import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');
const UI = resolve(SRC, 'lib/components/ui');
const ROW_COMPONENTS = ['checkbox-row/checkbox-row.svelte', 'switch-row/switch-row.svelte'];

function svelteFiles(dir: string = SRC): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : svelteFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('control rows lean on the native label association', () => {
	for (const file of ROW_COMPONENTS) {
		it(`${file} associates its label instead of scripting the click`, () => {
			const source = readFileSync(join(UI, file), 'utf8');

			expect(source, 'the row has no <label for> — only the control itself would respond').toMatch(
				/<label[\s\S]{0,80}for=\{/
			);
			expect(source, 'a scripted row click fires on top of the label and cancels it out').not.toMatch(/onclick=\{/);
		});
	}

	for (const control of ['Checkbox', 'Switch'] as const) {
		it(`pairs a bare ${control} with label text nowhere outside ${control}Row`, () => {
			const home = control === 'Checkbox' ? 'checkbox-row' : 'switch-row';
			const offenders = svelteFiles()
				.filter((path) => !path.includes(home) && !path.includes('kitchen-sink'))
				.map((path) => ({ path: relative(SRC, path).replace(/\\/g, '/'), text: readFileSync(path, 'utf8') }))
				.filter(({ text }) => new RegExp(`<${control}\\b[\\s\\S]{0,400}?<(?:label|span|Label|p)\\b`).test(text))
				.filter(({ text }) => !new RegExp(`<label[^>]*for=\\{[\\s\\S]{0,400}?<${control}\\b`).test(text))
				.map(({ path }) => path);

			expect(offenders, `use ${control}Row so the row toggles and the spacing stays in one place`).toEqual([]);
		});
	}

	it('nudges the box off the text baseline nowhere', () => {
		const offenders = svelteFiles()
			.map((path) => ({ path: relative(SRC, path).replace(/\\/g, '/'), text: readFileSync(path, 'utf8') }))
			.filter(({ text }) => /<Checkbox\b[^>]*class="[^"]*\bm[tby]-/.test(text))
			.map(({ path }) => path);

		expect(offenders, 'items-start already centres a 20px box on a 20px line').toEqual([]);
	});
});

describe('an Alert with an icon never carries its own layout', () => {
	const LAYOUT = /\b(?:flex|grid|justify-(?:between|end)|items-(?:start|center|end))\b/;

	it('keeps layout classes out of every icon Alert', () => {
		const offenders = svelteFiles()
			.filter((path) => !path.includes('/ui/alert/'))
			.map((path) => ({ path: relative(SRC, path).replace(/\\/g, '/'), text: readFileSync(path, 'utf8') }))
			.flatMap(({ path, text }) =>
				[...text.matchAll(/<Alert\b([^>]*)>/g)]
					.filter((m) => /\bicon[=\s]/.test(m[1]))
					.filter((m) => {
						const cls = m[1].match(/class="([^"]*)"/);
						return cls !== null && LAYOUT.test(cls[1]);
					})
					.map(() => path)
			);

		expect(offenders, 'use NoticeBanner — layout on an icon Alert collapses the row').toEqual([]);
	});

	it('routes every title+body+action banner through NoticeBanner', () => {
		const offenders = svelteFiles()
			.filter((path) => !path.includes('notice-banner') && !path.includes('kitchen-sink'))
			.map((path) => ({ path: relative(SRC, path).replace(/\\/g, '/'), text: readFileSync(path, 'utf8') }))
			.filter(({ text }) =>
				[...text.matchAll(/<Alert\b[\s\S]*?<\/Alert>/g)].some(
					(m) => /<p\b[\s\S]*?<p\b/.test(m[0]) && /<Button\b/.test(m[0])
				)
			)
			.map(({ path }) => path);

		expect(offenders, 'a banner with title, body and an action belongs in NoticeBanner').toEqual([]);
	});
});
