import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

/**
 * Source-level guardrail for the root error page.
 *
 * Rendering ``page.error.message`` verbatim on the error page is a twofold
 * hazard:
 *
 *   1. Upstream errors (FastAPI's default 500 body is "Internal Error", plus
 *      anything Starlette / uvicorn can leak) arrive in English, which
 *      breaks the Russian UX that the rest of the app guarantees.
 *   2. Stack-trace strings or DB error text can surface unredacted to
 *      whoever triggered the 500.
 *
 * Both classes of leak are fixed by *never* interpolating
 * ``page.error.message`` in the template and always routing through the
 * status-code-keyed localized descriptions. This test reads the source of
 * ``+error.svelte`` and fails loudly if a future edit re-introduces the
 * raw-message branch.
 */
describe('routes/+error.svelte contract', () => {
	const errorPagePath = resolve(__dirname, '../../src/routes/+error.svelte');
	const source = readFileSync(errorPagePath, 'utf8');

	it('never interpolates raw page.error.message into the DOM', () => {
		// The raw-message interpolation takes the form ``{page.error.message}``
		// or ``{page.error?.message}`` inside Svelte templates. Reject both.
		expect(source).not.toMatch(/\{\s*page\.error\??\.message\s*\}/);
	});

	it('never conditions a branch on the presence of page.error.message', () => {
		// Guards against the pattern ``{#if page.error?.message}{page.error.message}{/if}``
		// even if someone re-introduces the interpolation through a local binding
		// — the conditional itself is what signalled the regression historically.
		expect(source).not.toMatch(/\{#if\s+page\.error\??\.message/);
	});

	it('routes every status branch through localized m.errors_* helpers', () => {
		// At minimum the four status branches we render must reference the
		// corresponding message function, so a future refactor can't silently
		// drop one and fall back to English.
		expect(source).toContain('m.errors_pagenotfounddesc');
		expect(source).toContain('m.errors_servererrordesc');
		expect(source).toContain('m.errors_accessdenieddesc');
		expect(source).toContain('m.errors_unexpectederror');
	});
});
