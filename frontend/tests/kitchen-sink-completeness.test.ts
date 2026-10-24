import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const UI_DIR = resolve(__dirname, '../src/lib/components/ui');
const SINK = readFileSync(resolve(__dirname, '../src/routes/dashboard/kitchen-sink/+page.svelte'), 'utf8');

const EXCLUDED: Record<string, string> = {
	'bottom-tab-bar': 'reads the router and live route state; visible on every mobile dashboard page',
	'command-palette': 'portal plus global hotkey plus focus trap; cannot sit inline in a gallery',
	'mobile-sort-selector': 'wraps table sort state; exercised on every list page',
	'navigation-progress': 'fires only during route transitions',
	'trial-banner': 'store-driven wrapper; its layout lives in notice-banner, which the gallery shows',
	'verify-banner': 'store-driven wrapper; its layout lives in notice-banner, which the gallery shows',
	'voice-orb': 'canvas brand element; the voice audition studio is its gallery'
};

describe('kitchen sink completeness', () => {
	it('compares real website lead, instruction, note and contextual link treatments', () => {
		const typography = SINK.split('data-website-typography>')[1]?.split('\n\t</section>')[0] ?? '';
		expect(typography).toContain('class="website-lead"');
		expect(typography).toContain('website_mcp_intro()');
		expect(typography).toContain('website_mcp_connect_desc()');
		expect(typography).toContain('website_mcp_client_key_input()');
		expect(typography.match(/class="website-text-link\b/g)).toHaveLength(2);
		const consent =
			SINK.match(/<CheckboxRow bind:checked=\{consentFootnoteOn\}[^>]*>[\s\S]*?<\/CheckboxRow>/)?.[0] ?? '';
		expect(consent).toContain('class="website-text-link underline"');
	});

	it('shows a composed website and the About intro alternatives using the real section owners', () => {
		const composition = SINK.split('data-website-composition>')[1]?.split('\n\t</section>')[0] ?? '';
		expect(composition).toMatch(
			/<PageHero[\s\S]*<Section>[\s\S]*<FounderCard[\s\S]*<FeatureCard[\s\S]*<FaqSection[\s\S]*<CtaSection/
		);
		expect(composition).toContain('websiteIntroCard');
		expect(composition).toContain('website_about_mission_description()');
	});

	const components = readdirSync(UI_DIR, { withFileTypes: true })
		.filter((entry) => entry.isDirectory())
		.map((entry) => entry.name);

	it('shows every ui component or names the reason it is absent', () => {
		const missing = components.filter(
			(name) => !SINK.includes(`#lib/components/ui/${name}/index.js'`) && !(name in EXCLUDED)
		);

		expect(missing).toEqual([]);
	});

	it('keeps no stale exclusions', () => {
		const stale = Object.keys(EXCLUDED).filter(
			(name) => SINK.includes(`#lib/components/ui/${name}/index.js'`) || !components.includes(name)
		);

		expect(stale).toEqual([]);
	});
});
