import { readFileSync, readdirSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const WEBSITE = resolve(__dirname, '../../src/routes/(website)');
const COMPONENTS = resolve(__dirname, '../../src/lib/components/website');

function pageFiles(dir: string = WEBSITE): string[] {
	return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
		const path = join(dir, entry.name);
		if (entry.isDirectory()) return pageFiles(path);
		return entry.name === '+page.svelte' ? [path] : [];
	});
}

function selfContainedSections(): string[] {
	return readdirSync(COMPONENTS)
		.filter((name) => name.endsWith('.svelte'))
		.filter((name) => /^<Section/m.test(readFileSync(join(COMPONENTS, name), 'utf8')))
		.map((name) => basename(name, '.svelte'));
}

function immersiveHeroes(): string[] {
	return pageFiles().filter((path) => /size="immersive"/.test(readFileSync(path, 'utf8')));
}

describe('website page composition', () => {
	it('finds the pages and components the guard is meant to cover', () => {
		expect(pageFiles().length).toBeGreaterThan(10);
		expect(immersiveHeroes().length).toBeGreaterThanOrEqual(3);
		expect(selfContainedSections().length).toBeGreaterThanOrEqual(4);
	});

	it('gives every immersive hero the orb that makes it the flagship treatment', () => {
		const offenders = immersiveHeroes()
			.filter((path) => !readFileSync(path, 'utf8').includes('<VoiceOrb'))
			.map((path) => path.split('(website)')[1]);

		expect(offenders).toEqual([]);
	});

	it('keeps every website card on the translucent material — opaque bg-card is a second surface language', () => {
		const surface = [...pageFiles(), ...readdirSync(COMPONENTS).map((name) => join(COMPONENTS, name))].filter((path) =>
			path.endsWith('.svelte')
		);
		const offenders = surface
			.filter((path) => /\bbg-card(?!\/)/.test(readFileSync(path, 'utf8')))
			.map((path) => path.split('/src/')[1]);

		expect(offenders).toEqual([]);
	});

	it('never nests a self-contained section component inside another Section', () => {
		const components = selfContainedSections();
		const offenders = pageFiles().flatMap((path) => {
			const blocks = readFileSync(path, 'utf8').match(/<Section[ >][\s\S]*?<\/Section>/g) ?? [];
			return blocks.flatMap((block) =>
				components
					.filter((component) => new RegExp(`<${component}[ />]`).test(block))
					.map((component) => `${path.split('(website)')[1]} wraps <${component}> in a <Section>`)
			);
		});

		expect(offenders).toEqual([]);
	});
});
