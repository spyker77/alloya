import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');
const CARD_IMPORT = /from '\$lib\/components\/ui\/card'/;
const BARE_HEADING = /<h[1-4][\s>]/;
const CARD_TITLE = /<CardTitle[\s>]/;
const ALLOWED: Record<string, string> = {
	'empty-state.svelte':
		'a deliberately title-less dashed panel; its h3 is the empty-state headline, sized by this primitive itself',
	'+page.svelte':
		'dashboard/teams renders a GRID of list-item cards; a 24px CardTitle per team would dwarf the grid, so the team name is a compact hand-set h3 by design',
	'LearningJournal.svelte':
		'the h3s are the day dividers of the learning timeline, outside every Card; the rule cards carry no title because the rule text is the body'
};

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('primitive adoption', () => {
	const files = sourceFiles(SRC);

	it('titles a Card with CardTitle, never a hand-rolled heading', () => {
		const offenders = files
			.filter((path) => !(path.split('/').pop()! in ALLOWED))
			.filter((path) => {
				const src = readFileSync(path, 'utf8');
				return CARD_IMPORT.test(src) && BARE_HEADING.test(src) && !CARD_TITLE.test(src);
			})
			.map((path) => path.split('/').pop()!);

		expect(offenders).toEqual([]);
	});

	it('keeps no stale allowances', () => {
		const names = new Set(files.map((path) => path.split('/').pop()!));
		const stale = Object.keys(ALLOWED).filter((name) => !names.has(name));

		expect(stale).toEqual([]);
	});
});
