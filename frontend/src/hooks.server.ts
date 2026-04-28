import type { Handle } from '@sveltejs/kit';

import { DEFAULT_LOCALE } from '$lib/i18n/runtime';

export const handle: Handle = ({ event, resolve }) =>
	resolve(event, {
		transformPageChunk: ({ html }) => html.replace('%lang%', DEFAULT_LOCALE)
	});
