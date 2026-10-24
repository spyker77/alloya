import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import adapter from '@sveltejs/adapter-node';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';
import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

const PUBLIC_ORIGIN = process.env.PUBLIC_BASE_URL || 'https://alloya.ru';
const THEME_SCRIPT_HASH: `sha256-${string}` = `sha256-${createHash('sha256')
	.update(readFileSync(new URL('./static/theme-init.js', import.meta.url)))
	.digest('base64')}`;

export default defineConfig(({ command }) => ({
	plugins: [
		tailwindcss(),
		sveltekit({
			preprocess: vitePreprocess(),
			adapter: adapter({ out: 'build', precompress: true }),
			csp: {
				mode: 'hash',
				directives: {
					'default-src': ['self'],
					'base-uri': ['self'],
					'object-src': ['none'],
					'form-action': ['self'],
					'script-src': ['self', 'https://mc.yandex.ru', THEME_SCRIPT_HASH],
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
				handleHttpError: ({ path, message }) => {
					if (path === '/docs') return;

					throw new Error(message);
				}
			},
			paths: { origin: command === 'build' ? PUBLIC_ORIGIN : undefined }
		})
	],
	build: {
		rolldownOptions: {
			output: {
				codeSplitting: {
					groups: [{ name: 'icons', test: /node_modules\/@lucide\/svelte\/dist\/icons\//, minShareCount: 2 }]
				}
			}
		}
	},
	server: {
		port: 3000,
		host: true,
		proxy: {
			'/api': {
				target: 'http://localhost:8000',
				changeOrigin: true,
				ws: true
			}
		}
	}
}));
