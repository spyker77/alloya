export type Locale = 'ru-RU';

export const DEFAULT_LOCALE: Locale = 'ru-RU';

export function getLocale(): Locale {
	return DEFAULT_LOCALE;
}

export function localizeHref(href: string): string {
	return href;
}

export function deLocalizeHref(href: string): string {
	return href;
}
