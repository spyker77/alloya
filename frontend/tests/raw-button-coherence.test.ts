import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../src');

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

function openingTags(src: string): { tag: string; line: number }[] {
	const tags: { tag: string; line: number }[] = [];
	for (const match of src.matchAll(/<button\b/g)) {
		const end = src.indexOf('>', match.index);
		tags.push({ tag: src.slice(match.index, end), line: src.slice(0, match.index).split('\n').length });
	}
	return tags;
}

describe('raw button coherence', () => {
	const files = sourceFiles(SRC);

	it('declares type on every raw button, so none silently submits its form', () => {
		const offenders = files.flatMap((path) =>
			openingTags(readFileSync(path, 'utf8'))
				.filter(({ tag }) => !/\btype=|\{type\}/.test(tag))
				.map(({ line }) => `${relative(SRC, path)}:${line}`)
		);

		expect(offenders).toEqual([]);
	});

	it('finds raw buttons to check, so the rule above cannot pass vacuously', () => {
		const total = files.reduce((sum, path) => sum + openingTags(readFileSync(path, 'utf8')).length, 0);

		expect(total).toBeGreaterThan(0);
	});

	it('detects an untyped button among explicitly typed controls', () => {
		const source =
			'<button type="button">Close</button>\n<button>Accidental submit</button>\n<button type="submit">Save</button>';
		const offenders = openingTags(source).filter(({ tag }) => !/\btype=|\{type\}/.test(tag));
		expect(offenders).toEqual([{ tag: '<button', line: 2 }]);
	});
});
