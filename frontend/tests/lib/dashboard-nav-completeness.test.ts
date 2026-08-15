import { readdirSync, readFileSync, statSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { ACCOUNT_ENTRY, ALL_NAV_ENTRIES, NAV_ENTRIES, NAV_GROUPS } from '$lib/data/dashboard-nav';

const ROUTES_DIR = resolve(__dirname, '../../src/routes/dashboard');
const PALETTE = readFileSync(
	resolve(__dirname, '../../src/lib/components/ui/command-palette/command-palette.svelte'),
	'utf8'
);
const LAYOUT = readFileSync(resolve(__dirname, '../../src/routes/dashboard/+layout.svelte'), 'utf8');

const NOT_IN_NAV: Record<string, string> = {
	'kitchen-sink': 'dev-only component gallery, deliberately unlisted'
};

function dashboardPages(): string[] {
	return readdirSync(ROUTES_DIR)
		.filter((name) => !name.startsWith('+') && !name.startsWith('['))
		.filter((name) => statSync(resolve(ROUTES_DIR, name)).isDirectory())
		.filter((name) => {
			try {
				return statSync(resolve(ROUTES_DIR, name, '+page.svelte')).isFile();
			} catch {
				return false;
			}
		});
}

describe('dashboard navigation completeness', () => {
	it('lists every dashboard page somewhere in the nav, or documents why not', () => {
		const listed = new Set(ALL_NAV_ENTRIES.map((entry) => entry.href.replace('/dashboard/', '')));
		const unreachable = dashboardPages().filter((page) => !listed.has(page) && !(page in NOT_IN_NAV));

		expect(unreachable).toEqual([]);
	});

	it('keeps no stale exclusions', () => {
		const pages = new Set(dashboardPages());
		expect(Object.keys(NOT_IN_NAV).filter((name) => !pages.has(name))).toEqual([]);
	});

	it('points every nav entry at a page that exists', () => {
		const pages = new Set(dashboardPages());
		const dangling = ALL_NAV_ENTRIES.filter(
			(entry) => entry.href !== '/dashboard' && !pages.has(entry.href.replace('/dashboard/', ''))
		).map((entry) => entry.href);

		expect(dangling).toEqual([]);
	});

	it('gives the command palette the same destinations as the sidebar', () => {
		expect(PALETTE).toContain('ALL_NAV_ENTRIES.map');
		expect(PALETTE).not.toMatch(/href: '\/dashboard\/[a-z]+'/);
	});

	it('builds the sidebar from the shared registry rather than a private copy', () => {
		expect(LAYOUT).toContain("from '$lib/data/dashboard-nav'");
		expect(LAYOUT).not.toMatch(/href: '\/dashboard\/[a-z]+'/);
	});

	it('keeps the account entry out of the working groups and every href unique', () => {
		expect(NAV_ENTRIES).not.toContainEqual(ACCOUNT_ENTRY);

		const hrefs = ALL_NAV_ENTRIES.map((entry) => entry.href);
		expect(new Set(hrefs).size).toBe(hrefs.length);
	});

	it('gives every entry search keywords, so the palette can actually find it', () => {
		const unsearchable = ALL_NAV_ENTRIES.filter((entry) => entry.keywords.length === 0).map((entry) => entry.href);

		expect(unsearchable).toEqual([]);
	});

	it('keeps the three groups balanced enough to read as groups', () => {
		expect(NAV_GROUPS.map((group) => group.length)).toEqual([3, 3, 3]);
	});

	it('lets the sidebar nav scroll instead of pushing the account link off-screen', () => {
		const nav = LAYOUT.match(/<nav\s+class="([^"]+)"/)?.[1] ?? '';

		expect(nav).toContain('min-h-0');
		expect(nav).toContain('overflow-y-auto');
		expect(nav).toContain('flex-1');
	});

	it('pins the sidebar header and footer so only the nav takes the squeeze', () => {
		const header = LAYOUT.match(/<div class="flex h-16([^"]*)"/)?.[1] ?? '';
		const footer = LAYOUT.match(/<!-- User section -->\s*<div class="([^"]+)"/)?.[1] ?? '';

		expect(header).toContain('shrink-0');
		expect(footer).toContain('shrink-0');
	});
});
