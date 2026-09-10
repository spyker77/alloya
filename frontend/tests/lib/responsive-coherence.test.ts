import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');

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
	it('wraps save/cancel and delete groups in edit-form footers instead of clipping actions', () => {
		const offenders: string[] = [];
		for (const section of ['assistants', 'campaigns', 'teams']) {
			const path = `routes/dashboard/${section}/[id]/+page.svelte`;
			const source = readFileSync(resolve(SRC, path), 'utf8');
			const footer = source.match(
				/<div class="([^"]+)">\s*<div class="[^"]+">\s*(?:\{#if canEdit\}\s*)?<Button type="submit"/
			);
			expect(footer, `${path}: the tested footer must exist`).not.toBeNull();
			const classes = footer![1].split(/\s+/);
			if (!classes.includes('flex-wrap') || !classes.some((token) => /^gap-(?:3|4)$/.test(token))) offenders.push(path);
		}
		expect(offenders).toEqual([]);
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
		const wrapper = dialog.match(/<div class="(mt-6[^"]*)">\s*\{@render footer\(\)\}/)?.[1] ?? '';

		expect(wrapper, 'the footer slot no longer lays the buttons out at all').toContain('flex');
		expect(wrapper, 'a row at 320px overflows past the left edge, where the button is unreachable').toContain(
			'flex-col-reverse'
		);
		expect(wrapper, 'the buttons never return to a row on wider screens').toMatch(/sm:flex-row/);
	});
});
