import { createHash } from 'node:crypto';
import adapter from '@sveltejs/adapter-node';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { SPECULATION_RULES_JSON } from './src/lib/speculation-rules.ts';

const PRERENDER_ORIGIN = process.env.PUBLIC_BASE_URL || 'https://alloya.ru';
const speculationHash = `sha256-${createHash('sha256').update(SPECULATION_RULES_JSON).digest('base64')}`;

/** @type {import('@sveltejs/kit').Config} */
const config = {
	preprocess: vitePreprocess(),
	kit: {
		adapter: adapter({
			out: 'build',
			precompress: true
		}),
		csp: {
			mode: 'hash',
			directives: {
				'default-src': ['self'],
				'base-uri': ['self'],
				'object-src': ['none'],
				'form-action': ['self'],
				'script-src': ['self', 'https://mc.yandex.ru', speculationHash],
				'style-src': ['self', 'unsafe-inline'],
				'font-src': ['self', 'data:'],
				'img-src': ['self', 'data:', 'https:'],
				'connect-src': ['self', 'wss:', 'https:'],
				'media-src': ['self', 'https:', 'blob:'],
				'worker-src': ['self', 'blob:'],
				'frame-ancestors': ['none']
			}
		},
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
