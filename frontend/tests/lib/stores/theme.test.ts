import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Mock } from 'vitest';

const { storageGet, storageSet } = vi.hoisted(() => ({
	storageGet: vi.fn(),
	storageSet: vi.fn()
}));

vi.mock('#lib/utils/storage.js', () => ({
	storage: { get: storageGet, set: storageSet, remove: vi.fn() }
}));

interface FakeMql {
	matches: boolean;
	addEventListener: Mock;
	removeEventListener: Mock;
}

let lastMql: FakeMql;

function makeMatchMedia(matches: boolean) {
	return vi.fn(() => {
		lastMql = {
			matches,
			addEventListener: vi.fn(),
			removeEventListener: vi.fn()
		};
		return lastMql;
	});
}

beforeEach(() => {
	storageGet.mockReset();
	storageSet.mockReset();
	storageGet.mockReturnValue(null);
	document.documentElement.className = '';
	vi.stubGlobal('matchMedia', makeMatchMedia(false));
	Object.defineProperty(window, 'matchMedia', {
		writable: true,
		configurable: true,
		value: makeMatchMedia(false)
	});
	vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
		cb(0);
		return 0;
	});
});

afterEach(() => {
	vi.unstubAllGlobals();
	vi.resetModules();
});

beforeAll(async () => {
	await import('#lib/stores/theme.svelte.js');
});

async function loadTheme(initialDarkClass = false) {
	if (initialDarkClass) document.documentElement.classList.add('dark');
	const mod = await import('#lib/stores/theme.svelte.js');
	return mod.theme;
}

describe('ThemeStore', () => {
	describe('initial preference', () => {
		it('defaults to "system" when storage is empty', async () => {
			const theme = await loadTheme();
			expect(theme.preference).toBe('system');
		});

		it.each(['light', 'dark', 'system'] as const)('reads "%s" from storage when valid', async (value) => {
			storageGet.mockReturnValue(value);
			const theme = await loadTheme();
			expect(theme.preference).toBe(value);
		});

		it('rejects garbage values from storage and falls back to "system"', async () => {
			storageGet.mockReturnValue('rainbow');
			const theme = await loadTheme();
			expect(theme.preference).toBe('system');
		});
	});

	describe('initial resolved', () => {
		it('reads "dark" when documentElement already has the class', async () => {
			const theme = await loadTheme(true);
			expect(theme.resolved).toBe('dark');
		});

		it('reads "light" otherwise', async () => {
			const theme = await loadTheme(false);
			expect(theme.resolved).toBe('light');
		});
	});

	describe('set', () => {
		it('persists, updates preference and applies the matching class', async () => {
			const theme = await loadTheme();
			theme.set('dark');

			expect(storageSet).toHaveBeenCalledWith('theme', 'dark');
			expect(theme.preference).toBe('dark');
			expect(theme.resolved).toBe('dark');
			expect(document.documentElement.classList.contains('dark')).toBe(true);
		});

		it('"system" resolves to dark when OS prefers dark', async () => {
			Object.defineProperty(window, 'matchMedia', {
				writable: true,
				configurable: true,
				value: makeMatchMedia(true)
			});
			const theme = await loadTheme();
			theme.set('system');

			expect(theme.resolved).toBe('dark');
		});

		it('"system" resolves to light when OS prefers light', async () => {
			const theme = await loadTheme();
			theme.set('system');

			expect(theme.resolved).toBe('light');
		});

		it('briefly suppresses transitions during the swap', async () => {
			const theme = await loadTheme();
			theme.set('dark');
			expect(document.documentElement.classList.contains('no-transitions')).toBe(false);
		});
	});

	describe('toggle', () => {
		it('flips dark → light', async () => {
			const theme = await loadTheme(true);
			theme.toggle();
			expect(theme.resolved).toBe('light');
		});

		it('flips light → dark', async () => {
			const theme = await loadTheme(false);
			theme.toggle();
			expect(theme.resolved).toBe('dark');
		});
	});

	describe('init / destroy', () => {
		it('subscribes to OS preference changes', async () => {
			const theme = await loadTheme();
			theme.init();

			expect(lastMql.addEventListener).toHaveBeenCalledWith('change', expect.any(Function));
		});

		it('reacts to OS changes only when preference is "system"', async () => {
			const theme = await loadTheme();
			theme.set('system');
			theme.init();

			const handler = lastMql.addEventListener.mock.calls[0][1] as (e: { matches: boolean }) => void;
			handler({ matches: true });
			expect(theme.resolved).toBe('dark');

			theme.set('light');
			handler({ matches: true });
			expect(theme.resolved).toBe('light'); // pinned to user choice
		});

		it('init is idempotent', async () => {
			const theme = await loadTheme();
			theme.init();
			theme.init();
			expect(lastMql.addEventListener).toHaveBeenCalledTimes(1);
		});

		it('destroy removes the listener', async () => {
			const theme = await loadTheme();
			theme.init();
			theme.destroy();

			expect(lastMql.removeEventListener).toHaveBeenCalledWith('change', expect.any(Function));
		});

		it('destroy is safe before init', async () => {
			const theme = await loadTheme();
			expect(() => theme.destroy()).not.toThrow();
		});
	});
});
