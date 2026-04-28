import { browser } from '$app/environment';
import { storage } from '$lib/storage';

// The user-facing preference. ``'system'`` means "follow the OS" and
// resolves at read time — it is never applied to the DOM directly.
export type Theme = 'light' | 'dark' | 'system';

export type ResolvedTheme = 'light' | 'dark';

function getInitialPreference(): Theme {
	const stored = storage.get('theme');
	if (stored === 'light' || stored === 'dark' || stored === 'system') {
		return stored;
	}
	return 'system';
}

function systemPrefersDark(): boolean {
	return browser && window.matchMedia('(prefers-color-scheme: dark)').matches;
}

function applyTheme(resolved: ResolvedTheme, instant = false) {
	if (!browser) return;

	const root = document.documentElement;

	// Disable transitions during theme change for instant switch
	if (instant) {
		root.classList.add('no-transitions');
	}

	root.classList.toggle('dark', resolved === 'dark');

	// Re-enable transitions after the class change has been painted.
	if (instant) {
		requestAnimationFrame(() => {
			requestAnimationFrame(() => {
				root.classList.remove('no-transitions');
			});
		});
	}
}

class ThemeStore {
	// What the user chose. Can be ``'system'`` — meaning "follow OS".
	// Never read this to decide what to display; use ``resolved`` instead.
	#preference = $state<Theme>(getInitialPreference());

	#systemIsDark = $state<boolean>(systemPrefersDark());

	#initialized = false;
	#mediaQueryCleanup: (() => void) | null = null;

	constructor() {
		// Apply initial theme on creation (client-side only).
		if (browser) {
			applyTheme(this.resolved);
		}
	}

	get preference(): Theme {
		return this.#preference;
	}

	get resolved(): ResolvedTheme {
		if (this.#preference === 'system') {
			return this.#systemIsDark ? 'dark' : 'light';
		}
		return this.#preference;
	}

	set(value: Theme) {
		storage.set('theme', value);
		this.#preference = value;
		if (browser) {
			applyTheme(this.resolved, true); // Instant switch for user actions
		}
	}

	toggle() {
		this.set(this.resolved === 'dark' ? 'light' : 'dark');
	}

	init() {
		if (!browser || this.#initialized) return;
		this.#initialized = true;

		const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
		const handler = (e: MediaQueryListEvent) => {
			this.#systemIsDark = e.matches;
			if (this.#preference === 'system') {
				applyTheme(this.resolved, true);
			}
		};
		mediaQuery.addEventListener('change', handler);
		this.#mediaQueryCleanup = () => mediaQuery.removeEventListener('change', handler);

		// Apply stored theme (not instant on page load — no transition needed).
		applyTheme(this.resolved, false);
	}

	destroy() {
		this.#mediaQueryCleanup?.();
		this.#mediaQueryCleanup = null;
	}
}

export const theme = new ThemeStore();
