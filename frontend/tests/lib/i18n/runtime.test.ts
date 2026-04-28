import { describe, expect, it } from 'vitest';

import { DEFAULT_LOCALE, deLocalizeHref, getLocale, localizeHref } from '$lib/i18n/runtime';

/**
 * Runtime helpers are trivial today (single-locale app), but the contract —
 * href pass-through and current locale reported — is what other modules rely
 * on. Pinning it down prevents a future multi-locale refactor from silently
 * breaking call sites that expected the no-op behaviour.
 */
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
