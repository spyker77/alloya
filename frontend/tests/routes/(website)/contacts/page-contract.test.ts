import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { CONTACTS, BRAND } from '#lib/identity.js';
import { LEGAL } from '#lib/legal.js';

describe('routes/(website)/contacts/+page.svelte contract', () => {
	const pagePath = resolve(__dirname, '../../../../src/routes/(website)/contacts/+page.svelte');
	const source = readFileSync(pagePath, 'utf8');

	it('imports the canonical identity + legal constants', () => {
		expect(source).toContain("from '#lib/identity.js'");
		expect(source).toContain("from '#lib/legal.js'");
	});

	it('renders contact addresses from CONTACTS, not literals', () => {
		expect(source).toContain('CONTACTS.SUPPORT_EMAIL');
		expect(source).toContain('CONTACTS.CEO_TELEGRAM_URL');
		expect(source).toContain('CONTACTS.CTO_TELEGRAM_URL');
	});

	it('renders legal entity fields from LEGAL, not literals', () => {
		expect(source).toContain('LEGAL.ENTITY_NAME');
		expect(source).toContain('LEGAL.INN');
		expect(source).toContain('LEGAL.OGRNIP');
		expect(source).not.toContain('LEGAL.KPP');
	});

	it('contains no @alloya.ru string literal (must come from CONTACTS)', () => {
		expect(source).not.toMatch(/@alloya\.ru/);
	});

	it('CONTACTS / LEGAL / BRAND have non-empty canonical values', () => {
		expect(CONTACTS.SUPPORT_EMAIL).toMatch(/@alloya\.ru$/);
		expect(CONTACTS.CEO_TELEGRAM_URL).toMatch(/^https:\/\/t\.me\//);
		expect(CONTACTS.CTO_TELEGRAM_URL).toMatch(/^https:\/\/t\.me\//);
		expect(BRAND.DOMAIN).toBe('alloya.ru');
		expect(LEGAL.ENTITY_NAME).toBeTruthy();
	});
});
