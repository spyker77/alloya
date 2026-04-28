import { describe, expect, it } from 'vitest';

import { DEFAULT_LOCALE, deLocalizeHref, getLocale, localizeHref } from '$lib/i18n/runtime';

describe('i18n runtime (single-locale)', () => {
	it('getLocale returns the default locale', () => {
		expect(getLocale()).toBe(DEFAULT_LOCALE);
	});

	it('localizeHref is a pass-through', () => {
		expect(localizeHref('/pricing')).toBe('/pricing');
		expect(localizeHref('/dashboard/settings?tab=billing')).toBe('/dashboard/settings?tab=billing');
	});

	it('deLocalizeHref is a pass-through', () => {
		expect(deLocalizeHref('/pricing')).toBe('/pricing');
	});
});
