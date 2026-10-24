import { readdirSync, readFileSync, statSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { ACCOUNT_ENTRY, ALL_NAV_ENTRIES, CREATE_ACTIONS, NAV_ENTRIES, NAV_GROUPS } from '#lib/data/dashboard-nav.js';

const ROUTES_DIR = resolve(__dirname, '../../../src/routes/dashboard');
const PALETTE = readFileSync(
	resolve(__dirname, '../../../src/lib/components/ui/command-palette/command-palette.svelte'),
	'utf8'
);
const LAYOUT = readFileSync(resolve(__dirname, '../../../src/routes/dashboard/+layout.svelte'), 'utf8');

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

	it('offers every create page as a palette action', () => {
		const creatable = readdirSync(ROUTES_DIR, { withFileTypes: true })
			.filter((entry) => entry.isDirectory())
			.map((entry) => `/dashboard/${entry.name}/new`)
			.filter((href) => {
				try {
					return statSync(resolve(ROUTES_DIR, href.split('/')[2], 'new', '+page.svelte')).isFile();
				} catch {
					return false;
				}
			});
		expect(creatable.length).toBeGreaterThanOrEqual(3);

		const offered = new Set(CREATE_ACTIONS.map((entry) => entry.href));
		expect(creatable.filter((href) => !offered.has(href))).toEqual([]);
	});

	it('points every create action at a page that exists', () => {
		const missing = CREATE_ACTIONS.filter((entry) => {
			try {
				return !statSync(resolve(ROUTES_DIR, '..', '..', 'routes', entry.href.slice(1), '+page.svelte')).isFile();
			} catch {
				return true;
			}
		}).map((entry) => entry.href);
		expect(missing).toEqual([]);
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
		expect(LAYOUT).toContain("from '#lib/data/dashboard-nav.js'");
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
		const nav = LAYOUT.match(/<nav\b[^>]*?\sclass="([^"]+)"/s)?.[1] ?? '';

		expect(nav).toContain('min-h-0');
		expect(nav).toContain('overflow-y-auto');
		expect(nav).toContain('overflow-x-hidden');
		expect(nav).toContain('[scrollbar-gutter:stable]');
		expect(nav).toContain('flex-1');
	});

	it('shares the collapsed sizing and accessible label treatment across all sidebar controls', () => {
		expect(LAYOUT.match(/SIDEBAR_ITEM_CLASS,/g)).toHaveLength(4);
		expect(LAYOUT.match(/class=\{(?:cn\()?SIDEBAR_LABEL_CLASS/g)).toHaveLength(4);
		expect(LAYOUT).toContain('group-data-[collapsed=true]/sidebar:opacity-0');
		expect(LAYOUT).not.toContain('group-data-[collapsed=true]/sidebar:justify-center');
		expect(LAYOUT).not.toMatch(/group-data-\[collapsed=true\]\/sidebar:px-/);
		expect(LAYOUT).toContain('pointer-coarse:min-h-11');
		expect(LAYOUT).not.toContain('max-w-0 opacity-0');
	});

	it('pins the sidebar header and footer so only the nav takes the squeeze', () => {
		const aside = LAYOUT.slice(LAYOUT.indexOf('<aside'), LAYOUT.indexOf('</aside>'));
		const header = aside.match(/<div\s+class="([^"]*\bh-16\b[^"]*)"/)?.[1] ?? '';
		const footer = aside.slice(aside.indexOf('</nav>')).match(/<div class="([^"]+)"/)?.[1] ?? '';

		expect(header).toContain('shrink-0');
		expect(footer).toContain('shrink-0');
	});
});
