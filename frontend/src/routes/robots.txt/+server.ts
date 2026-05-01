import type { RequestHandler } from './$types';

export const GET: RequestHandler = async () => {
	const aiBots = [
		'GPTBot',
		'ChatGPT-User',
		'OAI-SearchBot',
		'PerplexityBot',
		'ClaudeBot',
		'Google-Extended',
		'YandexBot'
	];

	const aiBotStanzas = aiBots
		.map(
			(bot) => `User-agent: ${bot}
Allow: /
Disallow: /dashboard
Disallow: /dashboard/*
Disallow: /api
Disallow: /api/*
Disallow: /login
Disallow: /register
Disallow: /join
`
		)
		.join('\n');

	const robotsTxt = `User-agent: *
Allow: /

Disallow: /dashboard
Disallow: /dashboard/*
Disallow: /api
Disallow: /api/*
Disallow: /login
Disallow: /register
Disallow: /join

${aiBotStanzas}
Sitemap: https://alloya.ru/sitemap.xml
`;

	return new Response(robotsTxt, {
		headers: {
			'Content-Type': 'text/plain',
			'Cache-Control': 'max-age=86400'
		}
	});
};
