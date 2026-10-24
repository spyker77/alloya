import type { Handle } from '@sveltejs/kit/hooks';
import themeInit from '../static/theme-init.js?raw';

import { DEFAULT_LOCALE } from '#lib/i18n/runtime.js';

export const handle: Handle = ({ event, resolve }) =>
	resolve(event, {
		transformPageChunk: ({ html }) =>
			html.replace('%lang%', DEFAULT_LOCALE).replace('%theme_script%', () => `<script>${themeInit}</script>`),
		preload: ({ type, path }) =>
			type === 'js' ||
			type === 'css' ||
			(type === 'font' && path.endsWith('.woff2') && /(?:unbounded|onest)-(?:cyrillic|latin)-wght-normal/.test(path))
	});
