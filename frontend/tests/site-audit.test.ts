import { readdirSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { pageFindings, reportResults, sitemapPages } from '../scripts/audit-site.mjs';
import { GET } from '../src/routes/sitemap.xml/+server';
import { ASSISTANT_ROLES } from '#lib/data/assistant-roles.js';
import { INDUSTRY_VERTICALS } from '#lib/data/industry-verticals.js';
import { FORWARDING_OPERATORS } from '#lib/data/forwarding-operators.js';
import { MCP_INTEGRATIONS } from '#lib/data/mcp-integrations.js';

const ORIGIN = 'https://alloya.ru';
const CLEAN = {
	path: '/',
	status: 200,
	title: 'аллоя',
	desc: 'Description '.repeat(10),
	ogImage: `${ORIGIN}/og.png`,
	canonical: ORIGIN + '/',
	expectedCanonical: ORIGIN + '/',
	h1s: ['Page title'],
	overflow: 0,
	mobileOverflow: 0,
	imgNoAlt: 0,
	imgBroken: [],
	emptyLinks: 0,
	errors: [],
	failed: []
};

function sitemap(locations: string[]) {
	return `<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">${locations.map((loc) => `<url><loc>${loc}</loc></url>`).join('')}</urlset>`;
}

beforeEach(() => {
	vi.spyOn(console, 'log').mockImplementation(() => {});
	vi.spyOn(console, 'warn').mockImplementation(() => {});
	vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('site audit discovery', () => {
	it('audits the real sitemap, including every static marketing page and current catalog entry', async () => {
		const response = await GET({ url: new URL(ORIGIN) } as Parameters<typeof GET>[0]);
		const xml = await response.text();
		expect(xml).not.toContain('<lastmod>');
		const pages = sitemapPages(xml);
		const website = resolve(__dirname, '../src/routes/(website)');
		const staticPages = readdirSync(website, { recursive: true, withFileTypes: true })
			.filter((entry) => entry.isFile() && entry.name === '+page.svelte')
			.map((entry) => dirname(resolve(entry.parentPath, entry.name)).slice(website.length) || '/')
			.filter((path) => !path.includes('['));
		expect(new Set(pages.map((page) => page.path))).toEqual(
			new Set([
				...staticPages,
				...ASSISTANT_ROLES.map((role) => `/assistants/${role.slug}`),
				...INDUSTRY_VERTICALS.map((vertical) => `/solutions/${vertical.slug}`),
				...FORWARDING_OPERATORS.map((operator) => `/solutions/call-forwarding/${operator.slug}`),
				...MCP_INTEGRATIONS.map((integration) => `/mcp/${integration.slug}`)
			])
		);
		expect(pages.map((page) => page.path)).toEqual(
			expect.arrayContaining(['/assistants/satisfaction', '/mcp/openclaw', '/mcp/hermes'])
		);
	});

	it('picks up new sitemap entries without another page list and retains production canonicals for local audits', () => {
		expect(sitemapPages(sitemap([`${ORIGIN}/`, `${ORIGIN}/future-page`, `${ORIGIN}/future-page`]))).toEqual([
			{ path: '/', canonical: `${ORIGIN}/` },
			{ path: '/future-page', canonical: `${ORIGIN}/future-page` }
		]);
	});

	it('parses XML namespaces and escaped locations', () => {
		expect(
			sitemapPages(
				'<s:urlset xmlns:s="http://www.sitemaps.org/schemas/sitemap/0.9"><s:url><s:loc>https://alloya.ru/a&amp;b</s:loc></s:url></s:urlset>'
			)
		).toEqual([{ path: '/a&b', canonical: `${ORIGIN}/a&b` }]);
	});

	it.each([
		'',
		'<urlset>',
		'<html><body>Not a sitemap</body></html>',
		'<urlset/>',
		'<sitemapindex/>',
		'<urlset><url/></urlset>',
		'<urlset><url><loc>https://alloya.ru/</loc><loc>https://alloya.ru/a</loc></url></urlset>',
		sitemap(['/relative']),
		sitemap(['javascript:alert(1)']),
		sitemap(['https://user:secret@alloya.ru/']),
		sitemap([`${ORIGIN}/?tracking=1`]),
		sitemap([`${ORIGIN}/#fragment`]),
		sitemap([`${ORIGIN}//elsewhere.example/`]),
		sitemap([`${ORIGIN}/`, 'https://elsewhere.example/page'])
	])('fails closed on an unusable sitemap: %s', (xml) => {
		expect(() => sitemapPages(xml)).toThrow();
	});
});

describe('site audit verdict', () => {
	it('passes a clean page', () => {
		expect(pageFindings(CLEAN)).toEqual({ failures: [], warnings: [] });
		expect(reportResults([CLEAN])).toBe(0);
		expect(console.error).not.toHaveBeenCalled();
	});

	it.each([{ title: 'T'.repeat(61) }, { desc: 'Short but present' }, { desc: 'D'.repeat(161) }])(
		'reports metadata length suggestions without a failing verdict: %j',
		(patch) => {
			const page = { ...CLEAN, ...patch };
			expect(pageFindings(page).failures).toEqual([]);
			expect(pageFindings(page).warnings).toHaveLength(1);
			expect(reportResults([page])).toBe(0);
			expect(console.warn).toHaveBeenCalledWith(expect.stringContaining('ADVISORY ONLY'));
			expect(console.error).not.toHaveBeenCalled();
		}
	);

	it.each([
		{ status: 0 },
		{ status: 404 },
		{ status: 500 },
		{ title: '' },
		{ title: ' ' },
		{ desc: '' },
		{ desc: ' ' },
		{ ogImage: '' },
		{ canonical: '' },
		{ canonical: `${ORIGIN}/wrong` },
		{ h1s: [] },
		{ h1s: [''] },
		{ h1s: ['One', 'Two'] },
		{ overflow: 2 },
		{ mobileOverflow: 4 },
		{ imgNoAlt: 1 },
		{ imgBroken: ['/broken.png'] },
		{ emptyLinks: 1 },
		{ errors: ['Uncaught TypeError'] },
		{ failed: ['404 missing.js'] }
	])('fails on a defect even when metadata also has an advisory: %j', (patch) => {
		const page = { ...CLEAN, desc: 'Short', ...patch };
		expect(pageFindings(page).failures.length).toBeGreaterThan(0);
		expect(reportResults([page])).toBe(1);
		expect(console.error).toHaveBeenCalledWith(expect.stringContaining('FAILURES'));
	});

	it('reports navigation failures without pretending to have inspected missing metadata', () => {
		const page = { path: '/unreachable', fatal: 'Navigation timed out' };
		expect(pageFindings(page)).toEqual({ failures: ['FATAL Navigation timed out'], warnings: [] });
		expect(reportResults([page, CLEAN])).toBe(1);
	});

	it('cannot pass when no pages were audited', () => {
		expect(reportResults([])).toBe(1);
		expect(console.error).toHaveBeenCalledWith(expect.stringContaining('No pages audited'));
	});
});
