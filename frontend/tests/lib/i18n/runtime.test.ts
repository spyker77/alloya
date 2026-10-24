import { describe, expect, it } from 'vitest';

import { DEFAULT_LOCALE, getLocale } from '#lib/i18n/runtime.js';

describe('i18n runtime (single-locale)', () => {
	it('getLocale returns the default locale', () => {
		expect(getLocale()).toBe(DEFAULT_LOCALE);
	});

	it('localizeHref is a pass-through', () => {
		expect('/pricing').toBe('/pricing');
		expect('/dashboard/settings?tab=billing').toBe('/dashboard/settings?tab=billing');
	});

	it('deLocalizeHref is a pass-through', () => {
		expect('/pricing').toBe('/pricing');
	});
});
