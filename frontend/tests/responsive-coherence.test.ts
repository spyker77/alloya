import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../src');

const VIEWPORT = '(?:sm|md|lg|xl|2xl)';
const TABLE_SWITCH_BREAKPOINT = 'md';

function svelteFiles(dir: string = SRC): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : svelteFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

function read(file: string): { path: string; text: string } {
	return { path: relative(SRC, file), text: readFileSync(file, 'utf8') };
}

describe('responsive coherence', () => {
	it('protects both horizontal safe-area edges at viewport layout owners', () => {
		const missing: string[] = [];
		for (const path of [
			'app.css',
			'routes/dashboard/+layout.svelte',
			'routes/(auth)/+layout.svelte',
			'lib/components/ui/bottom-tab-bar/bottom-tab-bar.svelte',
			'lib/components/ui/dialog/dialog.svelte',
			'lib/components/ui/command-palette/command-palette.svelte'
		]) {
			const source = readFileSync(resolve(SRC, path), 'utf8');
			for (const side of ['left', 'right']) {
				if (!source.includes(`env(safe-area-inset-${side})`)) missing.push(`${path}: ${side}`);
			}
		}
		expect(missing).toEqual([]);
	});

	it('bounds command search vertically and lets only its results shrink and scroll', () => {
		const source = readFileSync(resolve(SRC, 'lib/components/ui/command-palette/command-palette.svelte'), 'utf8');
		expect(source.includes('sm:max-h-[calc(100dvh-'), 'viewport height bound').toBe(true);
		expect(/<Command.Root\s+class="[^"]*max-h-full/.test(source), 'bounded surface').toBe(true);
		expect(/<Command.List class="[^"]*min-h-0[^"]*overflow-y-auto/.test(source), 'scrollable results').toBe(true);
	});

	it('lets pagination controls wrap below their summary without shrinking touch targets', () => {
		const source = readFileSync(resolve(SRC, 'lib/components/ui/pagination/pagination.svelte'), 'utf8');
		expect(/<div class="[^"]*flex-wrap/.test(source), 'summary and controls may need separate rows').toBe(true);
		expect([...source.matchAll(/size="icon"/g)]).toHaveLength(4);
		expect(source.includes('pagination_page('), 'keep the full accessible page label').toBe(true);
	});

	it('keeps save/cancel and delete inside the same responsive footer owner', () => {
		for (const section of ['assistants', 'campaigns', 'teams']) {
			const path = `routes/dashboard/${section}/[id]/+page.svelte`;
			const source = readFileSync(resolve(SRC, path), 'utf8');
			const footer = source.match(
				/<ActionGroup layout="stack"[^>]*>\s*<ActionGroup layout="stack">\s*(?:\{#if canEdit\}\s*)?<Button type="submit"[\s\S]*?<\/ActionGroup>([\s\S]*?)<\/ActionGroup>/
			);
			expect(footer, `${path}: the tested footer must exist`).not.toBeNull();
			expect(footer![1], `${path}: deletion shares the outer layout`).toMatch(/<Button[\s\S]*?delete/i);
		}
	});

	it('uses the same responsive layout for account deletion and other account card actions', () => {
		const source = readFileSync(resolve(SRC, 'lib/components/settings/AccountTab.svelte'), 'utf8');
		const footers = [...source.matchAll(/<CardFooter\b[^>]*>([\s\S]*?)<\/CardFooter>/g)];
		expect(footers.length).toBeGreaterThan(0);
		for (const [, footer] of footers) {
			expect(footer.trim()).toMatch(/^<ActionGroup layout="stack">[\s\S]*<\/ActionGroup>$/);
		}
	});

	it('never sizes a container-query grid with viewport-breakpoint spans', () => {
		const offenders = svelteFiles()
			.map(read)
			.filter(({ text }) => /@[0-9a-z]+:grid-cols-/.test(text))
			.filter(({ text }) => new RegExp(`(?:^|[^@\\w])${VIEWPORT}:col-span-`).test(text))
			.map(({ path }) => path);

		expect(offenders).toEqual([]);
	});

	it('never pairs container-query columns with viewport-breakpoint gaps on one element', () => {
		const offenders: string[] = [];
		for (const { path, text } of svelteFiles().map(read)) {
			for (const [, classes] of text.matchAll(/class="([^"]*)"/g)) {
				const containerCols = /@[0-9a-z]+:grid-cols-/.test(classes);
				const viewportGap = new RegExp(`(?:^|[^@\\w])${VIEWPORT}:gap-`).test(classes);
				if (containerCols && viewportGap) offenders.push(`${path}: ${classes}`);
			}
		}

		expect(offenders).toEqual([]);
	});

	it('swaps every table for cards at one shared breakpoint', () => {
		const switches = svelteFiles()
			.map(read)
			.filter(({ text }) => /<Table[.\s>]|<table\b/.test(text))
			.flatMap(({ path, text }) =>
				[...text.matchAll(new RegExp(`hidden (${VIEWPORT}):block`, 'g'))].map((match) => ({
					path,
					breakpoint: match[1]
				}))
			);

		expect(switches.length).toBeGreaterThan(0);
		const divergent = switches.filter((s) => s.breakpoint !== TABLE_SWITCH_BREAKPOINT);
		expect(divergent.map((s) => `${s.path} switches at ${s.breakpoint}`)).toEqual([]);
	});

	it('hides the cards at the same breakpoint that reveals the table', () => {
		const mismatched: string[] = [];
		for (const { path, text } of svelteFiles().map(read)) {
			if (!/<Table[.\s>]|<table\b/.test(text)) continue;
			if (!new RegExp(`hidden ${VIEWPORT}:block`).test(text)) continue;
			for (const [, breakpoint] of text.matchAll(new RegExp(`\\b(${VIEWPORT}):hidden`, 'g'))) {
				if (breakpoint !== TABLE_SWITCH_BREAKPOINT) mismatched.push(`${path} hides cards at ${breakpoint}`);
			}
		}

		expect(mismatched).toEqual([]);
	});

	it('lays out dialog footer buttons in the shared Dialog, not per call site', () => {
		const offenders: string[] = [];
		for (const { path, text } of svelteFiles().map(read)) {
			for (const [body] of text.matchAll(/\{#snippet footer\(\)\}([\s\S]*?)\{\/snippet\}/g)) {
				if (/<div[^>]*class="[^"]*\bflex\b[^"]*"/.test(body)) offenders.push(path);
			}
		}

		expect(offenders, 'a call site rolls its own footer row — the two renderings drifted apart before').toEqual([]);
	});

	it('stacks dialog footer buttons below sm so none is pushed off the left edge', () => {
		const dialog = readFileSync(resolve(SRC, 'lib/components/ui/dialog/dialog.svelte'), 'utf8');
		const group = readFileSync(resolve(SRC, 'lib/components/ui/action-group/action-group.svelte'), 'utf8');

		expect(dialog).toMatch(/<ActionGroup layout="stack"[^>]*>\s*\{@render footer\(\)\}/);
		expect(group).toContain('grid w-full sm:flex sm:w-auto');
		expect(group).toContain('[&>*]:whitespace-normal');
		expect(group).toContain('[&>*]:min-h-max');
		expect(group).not.toContain('[&>*]:h-auto');
		expect(group).toContain('empty:hidden');
		expect(group).not.toMatch(/flex-\w+-reverse|\border-\d/);
	});
});
