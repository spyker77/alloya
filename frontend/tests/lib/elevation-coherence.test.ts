import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');

const ALLOWED: Record<string, string> = {
	'logo.svelte': 'tinted brand halo (shadow-primary/30) — a glow, not elevation; soft tokens are black-based'
};

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('elevation coherence', () => {
	it('keeps every shadow on the soft tokens — raw tailwind steps read as a second depth system', () => {
		const offenders = sourceFiles(SRC)
			.filter((path) => !(path.split('/').pop()! in ALLOWED))
			.filter((path) => /\bshadow-(sm|md|lg|xl|2xl)\b/.test(readFileSync(path, 'utf8')));

		expect(offenders).toEqual([]);
	});

	it('keeps no stale allowances', () => {
		const names = new Set(sourceFiles(SRC).map((path) => path.split('/').pop()!));
		const stale = Object.keys(ALLOWED).filter((name) => !names.has(name));

		expect(stale).toEqual([]);
	});
});
