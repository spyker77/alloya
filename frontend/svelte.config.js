import adapter from '@sveltejs/adapter-node';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

// Per-region builds set PUBLIC_BASE_URL via env; the prerender origin defaults
// to the RU production URL when unset (local dev / first-time build).
const PRERENDER_ORIGIN = process.env.PUBLIC_BASE_URL || 'https://alloya.ru';

/** @type {import('@sveltejs/kit').Config} */
const config = {
	preprocess: vitePreprocess(),
	kit: {
		adapter: adapter({
			out: 'build',
			precompress: true
		}),
		prerender: {
			origin: PRERENDER_ORIGIN,
			handleHttpError: ({ path, message }) => {
				if (path === '/docs') return;
				throw new Error(message);
			}
		}
	}
};

export default config;
