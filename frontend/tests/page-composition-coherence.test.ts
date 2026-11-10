import { readFileSync, readdirSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const WEBSITE = resolve(__dirname, '../src/routes/(website)');
const COMPONENTS = resolve(__dirname, '../src/lib/components/website');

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

function demoLandingPages(): string[] {
	return pageFiles().filter((path) =>
		(readFileSync(path, 'utf8').match(/<HeroSection\b[\s\S]*?<\/HeroSection>/g) ?? []).some((hero) =>
			/<LiveDemoCall\b/.test(hero)
		)
	);
}

describe('website page composition', () => {
	it('gives equivalent standalone introductions one lead style, including the client guides', () => {
		const css = readFileSync(resolve(COMPONENTS, '../../../app.css'), 'utf8');
		const leadStyle = css.match(/@utility website-lead\s*\{([^}]+)\}/)?.[1] ?? '';
		expect(leadStyle.split(/[\s;]+/)).toEqual(expect.arrayContaining(['text-lg', 'sm:text-xl', 'leading-relaxed']));
		for (const path of [
			join(WEBSITE, 'about/+page.svelte'),
			join(WEBSITE, 'mcp/+page.svelte'),
			join(COMPONENTS, 'McpClientPage.svelte')
		]) {
			const source = readFileSync(path, 'utf8');
			const intro = source.match(
				/<p\b[^>]*class="([^"]+)"[^>]*>\s*\{(?:m\.website_(?:about_mission_description|mcp_intro)\(\)|intro)\}/
			);
			expect(intro?.[1].split(/\s+/), path).toContain('website-lead');
		}
	});

	it('shares the primary brand colour for contextual links without a separate small-text shade', () => {
		const css = readFileSync(resolve(COMPONENTS, '../../../app.css'), 'utf8');
		const button = readFileSync(resolve(COMPONENTS, '../ui/button/button.svelte'), 'utf8');
		expect(button.match(/link: '([^']+)'/)?.[1].split(/\s+/)).toContain('text-primary');
		const linkStyle = css.match(/@utility website-text-link\s*\{([^}]+)\}/)?.[1] ?? '';
		expect(linkStyle.split(/[\s;]+/)).toEqual(
			expect.arrayContaining([
				'text-primary',
				'hover:underline',
				'focus-visible:underline',
				'focus-visible:ring-2',
				'focus-visible:ring-offset-2',
				'focus-visible:outline-hidden',
				'pointer-coarse:min-h-11'
			])
		);
		for (const path of [
			join(COMPONENTS, 'ComparisonSection.svelte'),
			join(COMPONENTS, 'McpClientPage.svelte'),
			join(WEBSITE, 'mcp/+page.svelte'),
			join(WEBSITE, 'contacts/+page.svelte'),
			join(WEBSITE, 'solutions/missed-calls/+page.svelte')
		]) {
			expect(readFileSync(path, 'utf8'), path).toMatch(/<a\b[^>]*class="[^"]*\bwebsite-text-link\b/);
		}
		const files = [
			...pageFiles(),
			...readdirSync(COMPONENTS)
				.filter((name) => name.endsWith('.svelte'))
				.map((name) => join(COMPONENTS, name))
		];
		const offenders = files.filter((path) =>
			[...readFileSync(path, 'utf8').matchAll(/<a\b[^>]*>/g)].some(([tag]) =>
				/class="[^"]*\btext-primary-\d+(?:\/\d+)?(?=[\s"])/.test(tag)
			)
		);
		expect(offenders).toEqual([]);
	});

	it('makes registration the primary action when the closing section invites a first trial', () => {
		for (const path of [
			'+page.svelte',
			'platform/+page.svelte',
			'pricing/+page.svelte',
			'assistants/[role]/+page.svelte'
		]) {
			const source = readFileSync(join(WEBSITE, path), 'utf8');
			const closing = source.match(/<CtaSection\b[\s\S]*?\/>/g);
			expect(closing, path).toHaveLength(1);
			expect(closing![0], path).toContain('primaryHref="/register"');
			expect(closing![0], path).toContain('primaryLabel={m.website_pricing_alt_cta_register()}');
			expect(closing![0], path).toContain(
				`secondaryHref="${path === 'pricing/+page.svelte' ? '/platform' : '/pricing'}"`
			);
		}
	});

	it('gives section boundaries one spacing owner, including comparison, FAQ and CTA blocks', () => {
		const section = readFileSync(join(COMPONENTS, 'Section.svelte'), 'utf8');
		expect(section).toContain('pb-24 sm:pb-36 lg:pb-48');
		expect(section).not.toMatch(/\b(?:pt|py)-\d/);
		expect(section).not.toMatch(/\bpad\??:/);

		const sections = selfContainedSections();
		expect(sections).toEqual(expect.arrayContaining(['ComparisonSection', 'FaqSection', 'CtaSection', 'TrustBar']));
	});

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

	it('gives every demo landing the full hero treatment — size and orb, not one or the other', () => {
		const landings = demoLandingPages();
		expect(landings.length).toBeGreaterThanOrEqual(5);

		const offenders = landings
			.map((path) => {
				const src = readFileSync(path, 'utf8');
				const missing = [
					/size="immersive"/.test(src) ? '' : 'size="immersive"',
					src.includes('<VoiceOrb') ? '' : '<VoiceOrb>'
				].filter(Boolean);
				return missing.length ? `${path.split('(website)')[1]} lacks ${missing.join(' + ')}` : '';
			})
			.filter(Boolean);

		expect(offenders).toEqual([]);
	});

	it('lets the demo widget own its own placement — a per-page wrapper is how mt-8 and mt-10 diverged', () => {
		const offenders = pageFiles()
			.filter((path) => /<div[^>]*max-w-2xl[^>]*>\s*<LiveDemoCall/.test(readFileSync(path, 'utf8')))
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

	it('keeps the platform feature stack alternating — one un-flipped row collapses the chess layout', () => {
		const src = readFileSync(resolve(WEBSITE, 'platform/+page.svelte'), 'utf8');
		const blocks = src.match(/<PlatformFeature\b[\s\S]*?\/>/g) ?? [];
		expect(blocks.length).toBeGreaterThanOrEqual(6);

		const offenders = blocks
			.map((block, i) => {
				const reversed = /\breverse\b/.test(block);
				const expected = i % 2 === 1;
				const title = block.match(/title=\{m\.(\w+)/)?.[1] ?? `block ${i}`;
				return reversed === expected ? '' : `${i}: ${title} (reverse=${reversed}, expected ${expected})`;
			})
			.filter(Boolean);

		expect(offenders).toEqual([]);
	});

	it('captures every screenshot the platform page renders — teams sat two months stale because the script never produced it', () => {
		const page = readFileSync(resolve(WEBSITE, 'platform/+page.svelte'), 'utf8');
		const script = readFileSync(resolve(__dirname, '../scripts/capture-marketing.mjs'), 'utf8');

		const referenced = [...page.matchAll(/image="\/images\/platform\/([a-z-]+)"/g)].map((mo) => mo[1]);
		const captured = new Set([...script.matchAll(/name: '([a-z-]+)'/g)].map((mo) => mo[1]));
		expect(referenced.length).toBeGreaterThanOrEqual(6);

		expect(referenced.filter((name) => !captured.has(name))).toEqual([]);
	});

	it('keeps the tile-card shell in one place — RoleGrid and OperatorGrid each had their own copy', () => {
		const files = [...pageFiles(), ...readdirSync(COMPONENTS).map((name) => join(COMPONENTS, name))].filter((path) =>
			path.endsWith('.svelte')
		);
		expect(files.length).toBeGreaterThan(20);

		const shell = ['grid', 'grid-rows-subgrid', 'justify-items-center', 'gap-3', 'rounded-xl', 'p-5', 'text-center'];
		const wearsShell = (source: string) =>
			[...source.matchAll(/class="([^"]*)"/g)].some((mo) => {
				const tokens = new Set(mo[1].split(/\s+/));
				return shell.every((token) => tokens.has(token));
			});
		const owners = files.filter((path) => wearsShell(readFileSync(path, 'utf8'))).map((path) => basename(path));

		expect(owners).toEqual(['TileCard.svelte']);
	});

	it('keeps the two page tiers apart — a PageHero page never wears the landing TrustBar', () => {
		const pages = pageFiles().map((path) => ({ path, src: readFileSync(path, 'utf8') }));
		const clean = pages.filter((p) => /<PageHero\b/.test(p.src));
		const landings = demoLandingPages().map((path) => ({ path, src: readFileSync(path, 'utf8') }));
		expect(clean.length).toBeGreaterThanOrEqual(6);
		expect(landings.length).toBeGreaterThanOrEqual(5);

		const mixed = clean.filter((p) => /<TrustBar\b/.test(p.src)).map((p) => p.path.split('(website)')[1]);
		expect(mixed).toEqual([]);

		const missing = landings.filter((p) => !/<TrustBar\b/.test(p.src)).map((p) => p.path.split('(website)')[1]);
		expect(missing).toEqual([]);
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
