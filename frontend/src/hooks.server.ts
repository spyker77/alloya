import type { Handle } from '@sveltejs/kit';

import { DEFAULT_LOCALE } from '$lib/i18n/runtime';

export const handle: Handle = ({ event, resolve }) =>
	resolve(event, {
		transformPageChunk: ({ html }) => html.replace('%lang%', DEFAULT_LOCALE),
		preload: ({ type, path }) =>
			type === 'js' ||
			type === 'css' ||
			(type === 'font' && path.endsWith('.woff2') && /(?:unbounded|onest)-(?:cyrillic|latin)-wght-normal/.test(path))
	});
