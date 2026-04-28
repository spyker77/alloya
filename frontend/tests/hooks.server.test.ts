import { describe, expect, it, vi } from 'vitest';

import { handle } from '../src/hooks.server';
import { DEFAULT_LOCALE } from '$lib/i18n/runtime';

/**
 * Contract test for the SvelteKit server handle hook.
 *
 * The hook's only job is to replace the ``%lang%`` placeholder in
 * ``app.html``'s ``<html lang="%lang%">`` with the app's current locale.
 * If ``app.html`` ever loses the placeholder, the hook's regex/string
 * changes, or the transform is dropped altogether, pages would ship with
 * a broken ``lang`` attribute and screen readers lose language context —
 * a WCAG 2.2 violation.
 */
describe('hooks.server — %lang% transform', () => {
	/** Build a minimal ``RequestEvent`` / ``resolve`` pair that exercises the transform. */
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

	it('DEFAULT_LOCALE is a well-formed BCP-47 tag', () => {
		expect(DEFAULT_LOCALE).toMatch(/^[a-z]{2,3}(-[A-Z]{2,4})?$/);
	});

	it('is a no-op when the placeholder is absent (idempotent on later chunks)', async () => {
		const response = await invoke('<div>no placeholder here</div>');
		const body = await response.text();
		expect(body).toBe('<div>no placeholder here</div>');
	});

	it('replaces exactly one occurrence — protects against hand-written %lang% in content', async () => {
		// The current implementation uses String.prototype.replace with a string needle,
		// so it replaces the FIRST occurrence only. That's the correct behaviour for a
		// single-placeholder template and keeps content that mentions "%lang%" literally
		// from being rewritten.
		const response = await invoke('<html lang="%lang%"><body>docs: use %lang% like this</body></html>');
		const body = await response.text();
		expect(body).toBe(`<html lang="${DEFAULT_LOCALE}"><body>docs: use %lang% like this</body></html>`);
	});
});
