import type { Handle } from '@sveltejs/kit';

import { DEFAULT_LOCALE } from '$lib/i18n/runtime';

/**
 * Injects the app's locale into the ``<html lang="%lang%">`` placeholder
 * defined in ``app.html``. Single-locale today — when a second locale ships,
 * this is where request-based resolution (cookie / Accept-Language / URL
 * segment) would go, feeding the same transform.
 */
export const handle: Handle = ({ event, resolve }) =>
	resolve(event, {
		transformPageChunk: ({ html }) => html.replace('%lang%', DEFAULT_LOCALE)
	});
