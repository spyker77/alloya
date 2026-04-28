import { browser } from '$app/environment';
import { storage } from '$lib/storage';

// The user-facing preference. ``'system'`` means "follow the OS" and
// resolves at read time — it is never applied to the DOM directly.
export type Theme = 'light' | 'dark' | 'system';

// The effective, on-screen theme. ``applyTheme`` and the DOM class only
// ever deal with this concrete shape, so downstream code never has to
// ask "what does 'system' mean right now?".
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

	// Live reflection of the OS preference. Updated by the media-query
	// listener wired up in ``init()``. Held as ``$state`` so that
	// ``resolved`` re-computes reactively when the user flips their OS
	// theme while the app is open with ``preference === 'system'``.
	#systemIsDark = $state<boolean>(systemPrefersDark());

	#initialized = false;
	#mediaQueryCleanup: (() => void) | null = null;

	constructor() {
		// Apply initial theme on creation (client-side only).
		if (browser) {
			applyTheme(this.resolved);
		}
	}

	/**
	 * The user's stored choice (``'light' | 'dark' | 'system'``).
	 *
	 * Use this only when you need to know whether the user opted into
	 * "follow OS" — e.g. a settings page that lets them pick between
	 * three radio buttons. Do **not** use it to render icons, labels,
	 * or pass into components that expect a concrete theme: those will
	 * break when the value is ``'system'``.
	 */
	get preference(): Theme {
		return this.#preference;
	}

	/**
	 * What's actually on screen (``'light' | 'dark'``).
	 *
	 * This is the single source of truth for the visible theme. Use it
	 * for toggle-button icons, aria-labels, ``<Toaster theme=...>``,
	 * and any branch that asks "are we in dark mode right now?". It
	 * tracks both the stored preference and — when that preference is
	 * ``'system'`` — the live OS setting.
	 */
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
		// Flip what the user *sees*, not what they stored. If their
		// preference was ``'system'`` this collapses it into an explicit
		// ``'light'`` or ``'dark'`` — matching the binary toggle UI,
		// which has no affordance for re-entering ``'system'`` (settings
		// owns that). Without this, a user whose OS is dark and whose
		// stored pref is ``'system'`` (the default for first-time
		// visitors!) would see no change on the first click: toggle
		// would go ``'system' → 'dark'``, which is the same visual.
		this.set(this.resolved === 'dark' ? 'light' : 'dark');
	}

	init() {
		if (!browser || this.#initialized) return;
		this.#initialized = true;

		// Listen for system theme changes. Updates ``#systemIsDark`` so
		// ``resolved`` stays accurate for any consumer that reads it,
		// and re-applies the DOM class only when the preference is
		// ``'system'`` (otherwise the stored preference wins and the
		// OS flip is irrelevant to what's displayed).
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
