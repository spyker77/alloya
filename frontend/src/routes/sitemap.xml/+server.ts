import type { RequestHandler } from './$types';
import { ASSISTANT_ROLES } from '$lib/data/assistant-roles';
import { INDUSTRY_VERTICALS } from '$lib/data/industry-verticals';
import { FORWARDING_OPERATORS } from '$lib/data/forwarding-operators';
import { MCP_INTEGRATIONS } from '$lib/data/mcp-integrations';
import { formatDateISO } from '$lib/utils';

export const prerender = true;

const pages = [
	{ path: '/', priority: '1.0', changefreq: 'weekly' },
	{ path: '/platform', priority: '0.8', changefreq: 'monthly' },
	{ path: '/technology', priority: '0.8', changefreq: 'monthly' },
	...ASSISTANT_ROLES.map((role) => ({
		path: `/assistants/${role.slug}`,
		priority: '0.6',
		changefreq: 'monthly' as const
	})),
	...INDUSTRY_VERTICALS.map((v) => ({
		path: `/solutions/${v.slug}`,
		priority: '0.9',
		changefreq: 'monthly' as const
	})),
	{ path: '/solutions/missed-calls', priority: '0.9', changefreq: 'monthly' },
	{ path: '/solutions/golosovoy-robot', priority: '0.9', changefreq: 'monthly' },
	{ path: '/solutions/call-forwarding', priority: '0.8', changefreq: 'monthly' },
	...FORWARDING_OPERATORS.map((operator) => ({
		path: `/solutions/call-forwarding/${operator.slug}`,
		priority: '0.7',
		changefreq: 'monthly' as const
	})),
	{ path: '/pricing', priority: '0.8', changefreq: 'monthly' },
	{ path: '/mcp', priority: '0.8', changefreq: 'monthly' },
	...MCP_INTEGRATIONS.map((i) => ({
		path: `/mcp/${i.slug}`,
		priority: '0.6',
		changefreq: 'monthly' as const
	})),
	{ path: '/partners', priority: '0.8', changefreq: 'monthly' },
	{ path: '/partner-agreement', priority: '0.5', changefreq: 'yearly' },
	{ path: '/terms', priority: '0.5', changefreq: 'yearly' },
	{ path: '/about', priority: '0.7', changefreq: 'monthly' },
	{ path: '/contacts', priority: '0.5', changefreq: 'yearly' },
	{ path: '/privacy', priority: '0.3', changefreq: 'yearly' }
];

export const GET: RequestHandler = async ({ url }) => {
	const today = formatDateISO(new Date());
	const origin = url.origin;

	const urls = pages.map(
		(page) => `  <url>
    <loc>${origin}${page.path}</loc>
    <lastmod>${today}</lastmod>
    <changefreq>${page.changefreq}</changefreq>
    <priority>${page.priority}</priority>
  </url>`
	);

	const sitemap = `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${urls.join('\n')}
</urlset>`;

	return new Response(sitemap, {
		headers: {
			'Content-Type': 'application/xml',
			'Cache-Control': 'max-age=3600'
		}
	});
};
