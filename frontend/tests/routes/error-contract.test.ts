import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

describe('routes/+error.svelte contract', () => {
	const errorPagePath = resolve(__dirname, '../../src/routes/+error.svelte');
	const source = readFileSync(errorPagePath, 'utf8');

	it('never interpolates raw page.error.message into the DOM', () => {
		// The raw-message interpolation takes the form ``{page.error.message}``
		// or ``{page.error?.message}`` inside Svelte templates. Reject both.
		expect(source).not.toMatch(/\{\s*page\.error\??\.message\s*\}/);
	});

	it('never conditions a branch on the presence of page.error.message', () => {
		expect(source).not.toMatch(/\{#if\s+page\.error\??\.message/);
	});

	it('routes every status branch through localized m.errors_* helpers', () => {
		expect(source).toContain('m.errors_pagenotfounddesc');
		expect(source).toContain('m.errors_servererrordesc');
		expect(source).toContain('m.errors_accessdenieddesc');
		expect(source).toContain('m.errors_unexpectederror');
	});
});
