/**
 * Locale constants + runtime helpers.
 *
 * The project ships Russian only today. ``DEFAULT_LOCALE`` is the single
 * source of truth; when a second locale ships, the ``getLocale`` body
 * becomes a real resolver (cookie / Accept-Language / URL segment) without
 * touching any of the 90 call sites that read through it. ``localizeHref``
 * and friends stay as call-site-compatible pass-throughs so the URL-prefix
 * story can be wired in the same module later.
 */

/** Supported locales. Union type so TypeScript catches stray values at compile time. */
export type Locale = 'ru-RU';

/** The app's active locale. Single source of truth for every ``Intl.*`` instance. */
export const DEFAULT_LOCALE: Locale = 'ru-RU';

/** BCP-47 tag used for ``Intl`` APIs, dates, currency, numeric formatting. */
export function getLocale(): Locale {
	return DEFAULT_LOCALE;
}

/** URL helpers — no-ops in single-locale mode. Kept for call-site compatibility. */
export function localizeHref(href: string): string {
	return href;
}

export function deLocalizeHref(href: string): string {
	return href;
}
