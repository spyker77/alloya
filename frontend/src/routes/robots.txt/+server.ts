import type { RequestHandler } from './$types';

export const GET: RequestHandler = async () => {
	const robotsTxt = `User-agent: *
Allow: /

Disallow: /dashboard
Disallow: /dashboard/*
Disallow: /api
Disallow: /api/*
Disallow: /login
Disallow: /register
Disallow: /join

Sitemap: https://alloya.ru/sitemap.xml
`;

	return new Response(robotsTxt, {
		headers: {
			'Content-Type': 'text/plain',
			'Cache-Control': 'max-age=86400'
		}
	});
};
