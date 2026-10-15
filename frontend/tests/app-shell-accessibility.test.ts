import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

const APP = readFileSync(resolve(__dirname, '../src/app.html'), 'utf8');
const WEBSITE_LAYOUT = readFileSync(resolve(__dirname, '../src/routes/(website)/+layout.svelte'), 'utf8');
const DASHBOARD_LAYOUT = readFileSync(resolve(__dirname, '../src/routes/dashboard/+layout.svelte'), 'utf8');
const SORTABLE_HEAD = readFileSync(
	resolve(__dirname, '../src/lib/components/ui/table/sortable-table-head.svelte'),
	'utf8'
);
const BOTTOM_TABS = readFileSync(
	resolve(__dirname, '../src/lib/components/ui/bottom-tab-bar/bottom-tab-bar.svelte'),
	'utf8'
);
const WEBSITE_HEADER = readFileSync(resolve(__dirname, '../src/lib/components/website/WebsiteHeader.svelte'), 'utf8');

describe('app shell accessibility', () => {
	it('renders one localized skip link for both application surfaces', () => {
		const skipLinks = `${APP}\n${WEBSITE_LAYOUT}`.match(/href="#main-content"/g) ?? [];

		expect(skipLinks).toHaveLength(1);
		expect(APP).toContain('Перейти к содержимому');
		expect(APP).not.toContain('Skip to content');
	});

	it('keeps the shared skip target on the website and dashboard', () => {
		expect(WEBSITE_LAYOUT).toContain('id="main-content"');
		expect(DASHBOARD_LAYOUT).toContain('id="main-content"');
	});

	it('exposes sortable-column state through the one shared header primitive', () => {
		expect(SORTABLE_HEAD).toContain('aria-sort={isActive');
		expect(SORTABLE_HEAD).toContain("'ascending'");
		expect(SORTABLE_HEAD).toContain("'descending'");
		const button = SORTABLE_HEAD.match(/<button\b[\s\S]*?<\/button>/)?.[0];
		expect(button).toContain('pointer-coarse:min-h-11');
		expect(button).toContain('pointer-coarse:min-w-11');
	});

	it('marks current destinations on desktop, mobile, and website navigation', () => {
		expect(DASHBOARD_LAYOUT).toContain('aria-current={isActive');
		expect(BOTTOM_TABS).toContain('aria-current={isActive');
		expect(WEBSITE_HEADER).toContain("active={isActive('/platform')}");
		expect(WEBSITE_HEADER).toContain("active={isActive('/technology')}");
	});

	it('uses the same rejection-safe transition coordinator on both app shells', () => {
		expect(DASHBOARD_LAYOUT).toContain('onNavigate(transitionNavigation)');
		expect(WEBSITE_LAYOUT).toContain('onNavigate(transitionNavigation)');
		expect(`${DASHBOARD_LAYOUT}\n${WEBSITE_LAYOUT}`).not.toContain('document.startViewTransition');
	});
});
