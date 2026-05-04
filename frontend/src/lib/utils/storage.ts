import { browser } from '$app/environment';

const DEFAULTS: Record<string, string> = {
	theme: 'system',
	'sidebar-collapsed': 'false'
};

function get(key: string): string | null {
	if (!browser) return DEFAULTS[key] ?? null;
	return localStorage.getItem(key) ?? DEFAULTS[key] ?? null;
}

function set(key: string, value: string | boolean): void {
	if (browser) localStorage.setItem(key, String(value));
}

function remove(key: string): void {
	if (browser) localStorage.removeItem(key);
}

export const storage = { get, set, remove };
