import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const CSS = readFileSync(resolve(__dirname, '../src/app.css'), 'utf8');
const SRC = resolve(__dirname, '../src');
const SURFACE_TOKENS = ['glass-frosted', 'glass', 'bg-card', 'bg-popover', 'bg-sidebar'];
const EDGE_TOKENS = [
	'border-border',
	'border-surface-border',
	'border-sidebar-border',
	'border-input',
	'border-transparent',
	'border-primary',
	'border-destructive',
	'border-muted',
	'border-white'
];
const SURFACE = new RegExp(`(?:^|[\\s'"\`(])(?:[a-z-]+:)*(${SURFACE_TOKENS.join('|')})(?=$|[\\s'"\`),])`);
const EDGE = new RegExp(`(?:^|[\\s'"\`(])(?:[a-z-]+:)*(${EDGE_TOKENS.join('|')})(?=$|[\\s'"\`),/])`);
const SHIPPED_DARK_RING = 'inset 0 1px 0 0 oklch(100% 0 0 / 0.05), 0 0 0 1px oklch(100% 0 0 / 0.1)';

interface ShadowLayer {
	inset: boolean;
	x: number;
	y: number;
	blur: number;
	spread: number;
	color: string;
}

function themeBlock(selector: string): string {
	const start = CSS.indexOf(`\n${selector} {`);
	expect(start, `${selector} block`).toBeGreaterThan(-1);
	const end = CSS.indexOf('\n}', start);
	return CSS.slice(start, end);
}

function splitTopLevel(value: string, separator: string): string[] {
	const parts: string[] = [];
	let depth = 0;
	let current = '';
	for (const char of value) {
		if (char === '(') depth++;
		if (char === ')') depth--;
		if (char === separator && depth === 0) {
			parts.push(current.trim());
			current = '';
		} else {
			current += char;
		}
	}
	if (current.trim()) parts.push(current.trim());
	return parts;
}

function parseLayer(layer: string): ShadowLayer {
	const parts = splitTopLevel(layer, ' ').filter(Boolean);
	const inset = parts.includes('inset');
	const lengths = parts.filter((part) => /^-?\d*\.?\d+(px)?$/.test(part)).map((part) => parseFloat(part));
	const color = parts.filter((part) => part !== 'inset' && !/^-?\d*\.?\d+(px)?$/.test(part)).join(' ');
	const [x = 0, y = 0, blur = 0, spread = 0] = lengths;
	return { inset, x, y, blur, spread, color };
}

function isTransparent(color: string): boolean {
	if (color === 'transparent') return true;
	const alpha = /\/\s*([\d.]+)\s*\)/.exec(color);
	return alpha !== null && parseFloat(alpha[1]) === 0;
}

function drawsHairline(layer: ShadowLayer): boolean {
	const oneLine = Math.abs(layer.spread) >= 1 || Math.abs(layer.x) >= 1 || Math.abs(layer.y) >= 1;
	return layer.blur === 0 && oneLine && !isTransparent(layer.color);
}

function shadowTokens(block: string): Record<string, ShadowLayer[]> {
	const tokens: Record<string, ShadowLayer[]> = {};
	for (const match of block.matchAll(/--(shadow-[a-z-]+):\s*([^;]+);/g)) {
		tokens[match[1]] = splitTopLevel(match[2], ',').map(parseLayer);
	}
	return tokens;
}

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

function classBlocks(source: string): string[] {
	const blocks: string[] = [];
	let index = 0;
	while ((index = source.indexOf('class=', index)) !== -1) {
		index += 6;
		const opener = source[index];
		if (opener === '"' || opener === "'") {
			const end = source.indexOf(opener, index + 1);
			blocks.push(source.slice(index + 1, end));
			index = end;
		} else if (opener === '{') {
			let depth = 0;
			let cursor = index;
			do {
				if (source[cursor] === '{') depth++;
				else if (source[cursor] === '}') depth--;
				cursor++;
			} while (depth > 0 && cursor < source.length);
			blocks.push(source.slice(index + 1, cursor - 1));
			index = cursor;
		}
	}
	return blocks.map((block) => block.replace(/\s+/g, ' '));
}

describe('elevation coherence: shadows are elevation, borders are edges', () => {
	it('composes primary-button elevation with utility focus rings instead of overwriting box-shadow', () => {
		const button = readFileSync(join(SRC, 'lib/components/ui/button/button.svelte'), 'utf8');
		expect(button).toContain('shadow-button');
		expect(CSS).toContain('--shadow-button:');
		expect(button).not.toMatch(/\bbox-shadow\s*:/);
	});

	it('recognises the dark ring that shipped as a hairline, so the guard is not blind', () => {
		const layers = splitTopLevel(SHIPPED_DARK_RING, ',').map(parseLayer);
		expect(layers.map(drawsHairline)).toEqual([true, true]);
		expect(drawsHairline(parseLayer('0 2px 8px -2px oklch(0% 0 0 / 0.5)'))).toBe(false);
		expect(drawsHairline(parseLayer('0 0 0 1px transparent'))).toBe(false);
	});

	it.each([':root', '.dark'])('%s shadow tokens never draw a hairline', (selector) => {
		const tokens = shadowTokens(themeBlock(selector));
		expect(Object.keys(tokens)).toEqual(expect.arrayContaining(['shadow-soft', 'shadow-soft-sm', 'shadow-soft-lg']));
		for (const [name, layers] of Object.entries(tokens)) {
			expect(layers.filter(drawsHairline).map(() => name)).toEqual([]);
		}
	});

	it('the elevation ring is gone for good', () => {
		expect(CSS).not.toContain('elevation-ring');
	});

	it('the surface edge is invisible in light, a hairline in dark, and exposed as a utility', () => {
		expect(themeBlock(':root')).toContain('--color-surface-border: transparent;');
		expect(themeBlock('.dark')).toContain('--color-surface-border: var(--color-border);');
		expect(CSS).toContain('--color-surface-border: var(--color-surface-border);');
	});

	it('every surface declares exactly one edge', () => {
		const missing: string[] = [];
		for (const file of sourceFiles(SRC)) {
			for (const block of classBlocks(readFileSync(file, 'utf8'))) {
				if (SURFACE.test(block) && !EDGE.test(block)) {
					missing.push(`${file.slice(SRC.length + 1)} :: ${block.slice(0, 80)}`);
				}
			}
		}
		expect(missing).toEqual([]);
	});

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
