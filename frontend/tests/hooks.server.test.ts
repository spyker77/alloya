import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it, vi } from 'vitest';

import { handle } from '../src/hooks.server';
import { DEFAULT_LOCALE } from '#lib/i18n/runtime.js';

describe('hooks.server — %lang% transform', () => {
	async function invoke(htmlChunk: string): Promise<Response> {
		const resolve = vi.fn(async (_event, opts) => {
			const transformed = opts?.transformPageChunk?.({ html: htmlChunk, done: true }) ?? htmlChunk;
			return new Response(transformed as string);
		});
		// eslint-disable-next-line @typescript-eslint/no-explicit-any
		return await handle({ event: {} as any, resolve: resolve as any });
	}

	it('replaces %lang% with DEFAULT_LOCALE in a realistic html chunk', async () => {
		const template = '<!doctype html><html lang="%lang%"><head></head><body></body></html>';
		const response = await invoke(template);
		const body = await response.text();
		expect(body).toContain(`<html lang="${DEFAULT_LOCALE}">`);
		expect(body).not.toContain('%lang%');
	});

	it('inlines the exact pre-paint theme script in the real document template even without SSR layout content', async () => {
		const template = readFileSync(resolve(__dirname, '../src/app.html'), 'utf8');
		const script = readFileSync(resolve(__dirname, '../static/theme-init.js'), 'utf8');
		const body = await (await invoke(template)).text();
		const inline = `<script>${script}</script>`;
		expect(body).toContain(inline);
		expect(body.indexOf(inline)).toBeGreaterThan(body.indexOf('%sveltekit.head%'));
		expect(body.indexOf(inline)).toBeLessThan(body.indexOf('</head>'));
		expect(body.split(inline)).toHaveLength(2);
		expect(body).not.toContain('%theme_script%');
	});

	it('DEFAULT_LOCALE is a well-formed BCP-47 tag', () => {
		expect(DEFAULT_LOCALE).toMatch(/^[a-z]{2,3}(-[A-Z]{2,4})?$/);
	});

	it('is a no-op when the placeholder is absent (idempotent on later chunks)', async () => {
		const response = await invoke('<div>no placeholder here</div>');
		const body = await response.text();
		expect(body).toBe('<div>no placeholder here</div>');
	});

	it('replaces exactly one occurrence — protects against hand-written %lang% in content', async () => {
		const response = await invoke('<html lang="%lang%"><body>docs: use %lang% like this</body></html>');
		const body = await response.text();
		expect(body).toBe(`<html lang="${DEFAULT_LOCALE}"><body>docs: use %lang% like this</body></html>`);
	});
});
