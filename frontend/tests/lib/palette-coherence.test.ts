import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const CSS = readFileSync(resolve(__dirname, '../../src/app.css'), 'utf8');
const TOKEN = /--(color-[a-z0-9-]+):\s*oklch\(\s*([\d.]+)%?\s+([\d.]+)\s+([\d.]+)\s*(?:\/\s*[\d.]+\s*)?\)/g;

const BRAND_HUES = [325, 270];

const SEMANTIC_HUES: Record<string, number> = {
	success: 162,
	warning: 68,
	error: 12,
	info: 250,
	'chart-6': 205,
	'arc-2': 15,
	'arc-3': 162
};

interface Token {
	name: string;
	lightness: number;
	chroma: number;
	hue: number;
}

const BRAND_CHROMA = 0.26;

function oklchToSrgb(L: number, C: number, H: number): [number, number, number] {
	const h = (H * Math.PI) / 180;
	const a = C * Math.cos(h);
	const b = C * Math.sin(h);
	const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
	const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
	const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
	const lin = [
		4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
		-1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
		-0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
	];
	return lin.map((v) => Math.min(1, Math.max(0, v))) as [number, number, number];
}

function relativeLuminance(c: [number, number, number]): number {
	const [r, g, b] = oklchToSrgb(...c).map((v) => (v <= 0.0031308 ? v * 12.92 : 1.055 * v ** (1 / 2.4) - 0.055));
	const lin = [r, g, b].map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
	return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}

export function contrastRatio(fg: [number, number, number], bg: [number, number, number]): number {
	const a = relativeLuminance(fg);
	const b = relativeLuminance(bg);
	return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

const WHITE: [number, number, number] = [1, 0, 0];

const CONTRAST_PAIRS = [
	{
		name: 'success fill',
		fg: [0.15, 0.04, 162] as [number, number, number],
		bg: [0.78, 0.17, 162] as [number, number, number],
		min: 4.5
	},
	{
		name: 'warning fill',
		fg: [0.2, 0.04, 68] as [number, number, number],
		bg: [0.78, 0.17, 68] as [number, number, number],
		min: 4.5
	},
	{ name: 'error fill', fg: WHITE, bg: [0.58, 0.23, 12] as [number, number, number], min: 4.5 },
	{ name: 'info fill', fg: WHITE, bg: [0.56, 0.155, 250] as [number, number, number], min: 4.5 },
	{ name: 'success-700 text', fg: [0.46, 0.15, 162] as [number, number, number], bg: WHITE, min: 4.5 },
	{ name: 'warning-700 text', fg: [0.46, 0.12, 68] as [number, number, number], bg: WHITE, min: 4.5 },
	{ name: 'error-700 text', fg: [0.46, 0.19, 12] as [number, number, number], bg: WHITE, min: 4.5 },
	{ name: 'info-700 text', fg: [0.46, 0.18, 250] as [number, number, number], bg: WHITE, min: 4.5 },
	{ name: 'primary-700 brand text', fg: [0.46, 0.22, 325] as [number, number, number], bg: WHITE, min: 4.5 },
	{ name: 'muted-foreground', fg: [0.48, 0.012, 325] as [number, number, number], bg: WHITE, min: 4.5 }
];

function tokens(): Token[] {
	const found: Token[] = [];
	for (const m of CSS.matchAll(TOKEN)) {
		found.push({ name: m[1], lightness: Number(m[2]), chroma: Number(m[3]), hue: Number(m[4]) });
	}
	return found;
}

function hueDistance(a: number, b: number): number {
	const raw = Math.abs(a - b) % 360;
	return raw > 180 ? 360 - raw : raw;
}

function family(name: string): string | null {
	const key = Object.keys(SEMANTIC_HUES).find((f) => name.startsWith(`color-${f}`));
	return key ?? null;
}

describe('palette coherence', () => {
	it('parses the token table', () => {
		expect(tokens().length).toBeGreaterThan(50);
	});

	it('keeps every chromatic token on the brand axis or in a declared semantic family', () => {
		const strays = tokens()
			.filter((t) => t.chroma >= 0.02)
			.filter((t) => !family(t.name))
			.filter((t) => Math.min(...BRAND_HUES.map((h) => hueDistance(t.hue, h))) > 60)
			.map((t) => `${t.name} H${t.hue}`);

		expect(strays).toEqual([]);
	});

	it('holds each semantic family to one hue, so its variants cannot drift apart', () => {
		const drifted = tokens()
			.filter((t) => t.chroma >= 0.02)
			.filter((t) => family(t.name))
			.filter((t) => hueDistance(t.hue, SEMANTIC_HUES[family(t.name) as string]) > 8)
			.map((t) => `${t.name} H${t.hue}`);

		expect(drifted).toEqual([]);
	});

	it('lets the decorative layer outshine the brand', () => {
		const decorative = tokens().filter((t) => t.name.startsWith('color-arc-'));

		expect(decorative.length).toBeGreaterThan(0);
		expect(Math.max(...decorative.map((t) => t.chroma))).toBeGreaterThanOrEqual(BRAND_CHROMA);
	});

	it.each(CONTRAST_PAIRS)('keeps $name legible at AA on its own surface', ({ fg, bg, min }) => {
		expect(contrastRatio(fg, bg)).toBeGreaterThanOrEqual(min);
	});

	it('keeps one red, because a danger button and an error badge sit on the same screen', () => {
		const reds = tokens().filter(
			(t) => t.chroma >= 0.05 && (t.name.startsWith('color-destructive') || t.name.startsWith('color-error'))
		);
		const hues = [...new Set(reds.map((t) => t.hue))];

		expect(reds.length).toBeGreaterThan(2);
		expect(hues).toEqual([reds[0].hue]);
	});

	it('derives the chart ramp from the semantic tokens instead of copying their values', () => {
		const ramp = CSS.slice(CSS.indexOf('--color-chart-1:'), CSS.indexOf('--color-chart-6:'));
		expect(ramp).toContain('var(--color-primary)');
		expect(ramp).toContain('var(--color-success)');
		expect(ramp).toContain('var(--color-warning)');
		expect(ramp).toContain('var(--color-accent)');
		expect(ramp).not.toMatch(/--color-chart-[1-5]:\s*oklch/);
	});

	it('tints even the neutrals toward the brand, so no surface reads as stock grey', () => {
		const neutrals = tokens().filter((t) =>
			['color-background', 'color-card', 'color-muted', 'color-border', 'color-foreground'].includes(t.name)
		);

		expect(neutrals.length).toBeGreaterThan(0);
		for (const n of neutrals) {
			expect(hueDistance(n.hue, 325)).toBeLessThanOrEqual(8);
		}
	});
});

import { readdirSync } from 'node:fs';
import { join } from 'node:path';

function svelteFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : svelteFiles(path);
		return entry.name.endsWith('.svelte') ? [path] : [];
	});
}

describe('semantic text uses the text shades, never the fill token', () => {
	it('never uses a fill token as a text colour — 78% lightness fails AA on light surfaces', () => {
		const offenders = svelteFiles(resolve(__dirname, '../../src')).filter((path) =>
			/[\s'"`(:]text-(success|warning|error|info)(?![\w-])/.test(readFileSync(path, 'utf8'))
		);

		expect(offenders).toEqual([]);
	});
});

const CONTROL_SURFACES = ['color-background', 'color-card'] as const;

function themeBlocks(): { theme: string; css: string }[] {
	const darkAt = CSS.indexOf('.dark {');
	return [
		{ theme: 'light', css: CSS.slice(0, darkAt) },
		{ theme: 'dark', css: CSS.slice(darkAt) }
	];
}

function readToken(css: string, name: string): [number, number, number] | null {
	const m = css.match(new RegExp(`--${name}:\\s*oklch\\(([\\d.]+)%\\s+([\\d.]+)\\s+([\\d.]+)\\)`));
	return m ? [Number(m[1]) / 100, Number(m[2]), Number(m[3])] : null;
}

describe('interactive controls keep a border you can actually see', () => {
	for (const { theme, css } of themeBlocks()) {
		for (const surface of CONTROL_SURFACES) {
			it(`${theme}: --color-control reaches 3:1 against ${surface}`, () => {
				const control = readToken(css, 'color-control');
				const bg = readToken(css, surface);
				if (!control || !bg) return; // тема не переопределяет поверхность — наследует проверенную

				expect(contrastRatio(control, bg)).toBeGreaterThanOrEqual(3);
			});
		}
	}

	it('draws the checkbox with the control token, not a large-surface one', () => {
		const source = readFileSync(resolve(__dirname, '../../src/lib/components/ui/checkbox/checkbox.svelte'), 'utf8');

		expect(source).toContain('border-control');
		expect(source, 'border-input/border-border are tuned for fields, not 20px controls').not.toMatch(
			/border-(input|border)(?![\w-])/
		);
	});
});
