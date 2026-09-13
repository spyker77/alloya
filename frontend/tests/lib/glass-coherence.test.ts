import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');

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
			.filter((path) => /backdrop-blur/.test(readFileSync(path, 'utf8')))
			.map((path) => path.slice(SRC.length + 1));

		expect(offenders).toEqual([]);
	});
});
