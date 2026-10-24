import { readdirSync, readFileSync, statSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { SOLUTIONS_NAV_ENTRIES, SOLUTIONS_NAV_GROUPS } from '#lib/data/solutions-nav.js';

const WEBSITE_DIR = resolve(__dirname, '../../../src/routes/(website)');
const HEADER = readFileSync(resolve(__dirname, '../../../src/lib/components/website/WebsiteHeader.svelte'), 'utf8');
const FOOTER = readFileSync(resolve(__dirname, '../../../src/lib/components/website/WebsiteFooter.svelte'), 'utf8');
const LAYOUT = readFileSync(resolve(WEBSITE_DIR, '+layout.svelte'), 'utf8');
const NOT_IN_NAV: Record<string, string> = {
	about: 'reached from the footer company column',
	contacts: 'reached from the footer company column',
	mcp: 'reached from the footer product column',
	partners: 'reached from the footer company column',
	'partner-agreement': 'reached from the footer company column',
	platform: 'top-level header link, not under Решения',
	pricing: 'top-level header link, not under Решения',
	technology: 'top-level header link, not under Решения',
	privacy: 'legal, footer only',
	terms: 'legal, footer only'
};

function solutionPages(): string[] {
	const dir = resolve(WEBSITE_DIR, 'solutions');
	return readdirSync(dir, { withFileTypes: true })
		.filter((entry) => entry.isDirectory() && !entry.name.startsWith('['))
		.map((entry) => `/solutions/${entry.name}`);
}

function topLevelPages(): string[] {
	return readdirSync(WEBSITE_DIR, { withFileTypes: true })
		.filter((entry) => entry.isDirectory() && !entry.name.startsWith('['))
		.filter((entry) => {
			try {
				return statSync(resolve(WEBSITE_DIR, entry.name, '+page.svelte')).isFile();
			} catch {
				return false;
			}
		})
		.map((entry) => entry.name);
}

describe('website navigation completeness', () => {
	it('lists every solutions landing in the Решения menu', () => {
		const pages = solutionPages();
		expect(pages.length).toBeGreaterThanOrEqual(3);

		const listed = new Set(SOLUTIONS_NAV_ENTRIES.map((entry) => entry.href));
		const dynamic = new Set(SOLUTIONS_NAV_ENTRIES.map((entry) => entry.href.split('/')[2]));
		const unreachable = pages.filter((href) => !listed.has(href) && !dynamic.has(href.split('/')[2]));

		expect(unreachable).toEqual([]);
	});

	it('documents every top-level page that is not under Решения', () => {
		const undocumented = topLevelPages().filter((name) => name !== 'solutions' && !(name in NOT_IN_NAV));

		expect(undocumented).toEqual([]);
	});

	it('keeps no stale exclusions', () => {
		const names = new Set(topLevelPages());
		expect(Object.keys(NOT_IN_NAV).filter((name) => !names.has(name))).toEqual([]);
	});

	it('renders the same source on desktop, mobile and footer — hand-maintained copies drift apart', () => {
		for (const [surface, source] of [
			['header', HEADER],
			['footer', FOOTER],
			['mobile tab bar', LAYOUT]
		] as const) {
			expect(source, `${surface} must read SOLUTIONS_NAV_*`).toMatch(/SOLUTIONS_NAV_(GROUPS|ENTRIES)/);
			expect(source, `${surface} must not re-derive the list`).not.toMatch(/INDUSTRY_VERTICALS|SCENARIO_LINKS/);
		}
	});

	it('gives every group a heading and every entry a label, tagline and destination', () => {
		expect(SOLUTIONS_NAV_GROUPS.length).toBeGreaterThan(1);

		for (const group of SOLUTIONS_NAV_GROUPS) {
			expect(group.heading()).not.toBe('');
			expect(group.entries.length).toBeGreaterThan(0);

			for (const entry of group.entries) {
				expect(entry.label()).not.toBe('');
				expect(entry.tagline()).not.toBe('');
				expect(entry.href).toMatch(/^\/solutions\//);
				expect(entry.tagline(), `tagline for ${entry.href}`).toMatch(/\.$/);
			}
		}
	});
});
