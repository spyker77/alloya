import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const SRC = resolve(__dirname, '../../src');
const CSS = readFileSync(resolve(SRC, 'app.css'), 'utf8');

const AMBIENT_ANIMATIONS: Record<string, string> = {
	'pulse-glow': 'ambient live-call glow; breathes on its own 2s rhythm',
	'ringing-pulse': 'incoming-ring pulse; carries the cadence of a ringing phone',
	'caret-blink': 'typing caret; blinks at the conventional 1s',
	'text-reveal-wipe': 'one-shot brand flourish on the website hero',
	'slide-hint': 'slide-to-answer sweep on the call-signature handset; carries the iOS lock-screen cadence'
};

function sourceFiles(dir: string): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return entry.name === 'generated' ? [] : sourceFiles(path);
		return entry.name.endsWith('.svelte') || entry.name.endsWith('.ts') ? [path] : [];
	});
}

describe('motion coherence', () => {
	const files = [...sourceFiles(SRC), resolve(SRC, 'app.css')];

	it('never hardcodes a duration class — feedback is duration-fast, reveals duration-slow', () => {
		const offenders = files.filter((path) => /[\s'"`]duration-\d+/.test(readFileSync(path, 'utf8')));

		expect(offenders).toEqual([]);
	});

	it('never transitions everything at once', () => {
		const offenders = files.filter((path) => /transition-all/.test(readFileSync(path, 'utf8')));

		expect(offenders).toEqual([]);
	});

	it('never invents an easing curve outside the named tokens', () => {
		const offenders = files.filter((path) =>
			readFileSync(path, 'utf8')
				.split('\n')
				.some((line) => line.includes('cubic-bezier(') && !/--ease-[a-z-]+:/.test(line))
		);

		expect(offenders).toEqual([]);
	});

	it('drives svelte transition directives through motionMs, not raw numbers', () => {
		const offenders = files.filter((path) =>
			/transition:\w+(?:\|\w+)?=\{\{[^}]*duration:\s*\d/.test(readFileSync(path, 'utf8'))
		);

		expect(offenders).toEqual([]);
	});

	it('keeps every registered animation on the duration tokens or in the ambient list', () => {
		const offenders = [...CSS.matchAll(/--animate-([a-z-]+):([^;]+);/g)]
			.filter(([, name, value]) => !value.includes('var(--motion-') && !(name in AMBIENT_ANIMATIONS))
			.map(([, name]) => name);

		expect(offenders).toEqual([]);
	});

	it('names every easing used by registered animations', () => {
		const offenders = [...CSS.matchAll(/--animate-([a-z-]+):([^;]+);/g)]
			.filter(([, , value]) => value.includes('cubic-bezier('))
			.map(([, name]) => name);

		expect(offenders).toEqual([]);
	});

	it('keeps the global reduced-motion contract', () => {
		expect(CSS).toContain('@media (prefers-reduced-motion: reduce)');
		expect(CSS).toContain('animation-duration: 0.01ms !important');
	});

	it('keeps no stale ambient exclusions', () => {
		const registered = new Set([...CSS.matchAll(/--animate-([a-z-]+):/g)].map(([, name]) => name));
		const stale = Object.keys(AMBIENT_ANIMATIONS).filter((name) => !registered.has(name));

		expect(stale).toEqual([]);
	});
});
