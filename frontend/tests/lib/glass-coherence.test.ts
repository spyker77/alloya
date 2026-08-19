import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');

const ALLOWED: Record<string, string> = {
	'websiteheader.svelte':
		'scrolled header needs the lg: breakpoint variant, and a utility class cannot carry a responsive prefix'
};

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('glass coherence', () => {
	it('routes every translucent surface through a named glass tier', () => {
		const files = sourceFiles(SRC);
		expect(files.length).toBeGreaterThan(100);

		const offenders = files
			.filter((path) => !(path.split('/').pop()!.toLowerCase() in ALLOWED))
			.filter((path) => /backdrop-blur/.test(readFileSync(path, 'utf8')))
			.map((path) => path.slice(SRC.length + 1));

		expect(offenders).toEqual([]);
	});

	it('keeps no stale allowances', () => {
		const names = new Set(sourceFiles(SRC).map((path) => path.split('/').pop()!.toLowerCase()));
		const stale = Object.keys(ALLOWED).filter((name) => !names.has(name));

		expect(stale).toEqual([]);
	});
});
