import { browser } from '$app/environment';
import { storage } from '$lib/utils/storage';

// User-facing preference. ``'system'`` resolves at read time — never applied
// directly to the DOM.
export type Theme = 'light' | 'dark' | 'system';

export type ResolvedTheme = 'light' | 'dark';

function getInitialPreference(): Theme {
	const stored = storage.get('theme');
	if (stored === 'light' || stored === 'dark' || stored === 'system') {
		return stored;
	}
	return 'system';
}

function getInitialResolved(): ResolvedTheme {
	if (!browser) return 'light';
	return document.documentElement.classList.contains('dark') ? 'dark' : 'light';
}

function systemPrefersDark(): boolean {
	return browser && window.matchMedia('(prefers-color-scheme: dark)').matches;
}

function applyTheme(resolved: ResolvedTheme, instant = false) {
	if (!browser) return;

	const root = document.documentElement;

	if (instant) {
		root.classList.add('no-transitions');
	}

	root.classList.toggle('dark', resolved === 'dark');

	const background = getComputedStyle(root).getPropertyValue('--color-background').trim();
	if (background) document.querySelector('meta[name="theme-color"]')?.setAttribute('content', background);

	if (instant) {
		requestAnimationFrame(() => {
			requestAnimationFrame(() => {
				root.classList.remove('no-transitions');
			});
		});
	}
}

class ThemeStore {
	#preference = $state<Theme>(getInitialPreference());
	#resolved = $state<ResolvedTheme>(getInitialResolved());

	#initialized = false;
	#mediaQueryCleanup: (() => void) | null = null;

	get preference(): Theme {
		return this.#preference;
	}

	get resolved(): ResolvedTheme {
		return this.#resolved;
	}

	set(value: Theme) {
		storage.set('theme', value);
		this.#preference = value;
		const next: ResolvedTheme = value === 'system' ? (systemPrefersDark() ? 'dark' : 'light') : value;
		this.#resolved = next;
		applyTheme(next, true);
	}

	toggle() {
		this.set(this.resolved === 'dark' ? 'light' : 'dark');
	}

	init() {
		if (!browser || this.#initialized) return;
		this.#initialized = true;

		const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
		const handler = (e: MediaQueryListEvent) => {
			if (this.#preference === 'system') {
				const next: ResolvedTheme = e.matches ? 'dark' : 'light';
				this.#resolved = next;
				applyTheme(next, true);
			}
		};
		mediaQuery.addEventListener('change', handler);
		this.#mediaQueryCleanup = () => mediaQuery.removeEventListener('change', handler);
	}

	destroy() {
		this.#mediaQueryCleanup?.();
		this.#mediaQueryCleanup = null;
	}
}

export const theme = new ThemeStore();
