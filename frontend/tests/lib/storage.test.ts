import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// Mock $app/environment before importing storage
vi.mock('$app/environment', () => ({
	browser: true
}));

describe('storage', () => {
	let storage: {
		get: (key: string) => string | null;
		set: (key: string, value: string | boolean) => void;
		remove: (key: string) => void;
	};
	let mockStorage: Record<string, string>;

	beforeEach(async () => {
		// Create mock localStorage
		mockStorage = {};
		const localStorageMock = {
			getItem: vi.fn((key: string) => mockStorage[key] ?? null),
			setItem: vi.fn((key: string, value: string) => {
				mockStorage[key] = value;
			}),
			removeItem: vi.fn((key: string) => {
				delete mockStorage[key];
			})
		};
		vi.stubGlobal('localStorage', localStorageMock);

		// Re-import to get fresh module
		vi.resetModules();
		const module = await import('$lib/utils/storage');
		storage = module.storage;
	});

	afterEach(() => {
		vi.unstubAllGlobals();
	});

	describe('get', () => {
		it('returns null for missing keys without defaults', () => {
			expect(storage.get('token')).toBe(null);
		});

		it('returns default for keys with defaults when not set', () => {
			expect(storage.get('theme')).toBe('system');
			expect(storage.get('sidebar-collapsed')).toBe('false');
		});

		it('returns stored string value', () => {
			mockStorage['token'] = 'my-token';
			expect(storage.get('token')).toBe('my-token');
		});

		it('returns stored theme value', () => {
			mockStorage['theme'] = 'dark';
			expect(storage.get('theme')).toBe('dark');
		});

		it('returns string as-is for all values', () => {
			mockStorage['sidebar-collapsed'] = 'true';
			expect(storage.get('sidebar-collapsed')).toBe('true');

			mockStorage['sidebar-collapsed'] = 'false';
			expect(storage.get('sidebar-collapsed')).toBe('false');

			mockStorage['locale'] = 'de';
			expect(storage.get('locale')).toBe('de');
		});
	});

	describe('set', () => {
		it('stores string value', () => {
			storage.set('token', 'new-token');
			expect(localStorage.setItem).toHaveBeenCalledWith('token', 'new-token');
			expect(mockStorage['token']).toBe('new-token');
		});

		it('stores theme value', () => {
			storage.set('theme', 'dark');
			expect(localStorage.setItem).toHaveBeenCalledWith('theme', 'dark');
			expect(mockStorage['theme']).toBe('dark');
		});

		it('stores boolean as string', () => {
			storage.set('sidebar-collapsed', true);
			expect(localStorage.setItem).toHaveBeenCalledWith('sidebar-collapsed', 'true');
			expect(mockStorage['sidebar-collapsed']).toBe('true');
		});

		it('stores false boolean as string', () => {
			storage.set('sidebar-collapsed', false);
			expect(localStorage.setItem).toHaveBeenCalledWith('sidebar-collapsed', 'false');
			expect(mockStorage['sidebar-collapsed']).toBe('false');
		});
	});

	describe('remove', () => {
		it('removes existing key', () => {
			mockStorage['token'] = 'my-token';
			storage.remove('token');
			expect(localStorage.removeItem).toHaveBeenCalledWith('token');
		});

		it('does not throw when removing non-existent key', () => {
			expect(() => storage.remove('token')).not.toThrow();
		});
	});
});

describe('storage SSR mode', () => {
	beforeEach(() => {
		vi.resetModules();
	});

	it('returns defaults during SSR (browser = false)', async () => {
		vi.doMock('$app/environment', () => ({
			browser: false
		}));

		const module = await import('$lib/utils/storage');
		const ssrStorage = module.storage;

		expect(ssrStorage.get('theme')).toBe('system');
		expect(ssrStorage.get('sidebar-collapsed')).toBe('false');
		expect(ssrStorage.get('token')).toBe(null);
	});

	it('no-ops set() during SSR', async () => {
		vi.doMock('$app/environment', () => ({
			browser: false
		}));

		const module = await import('$lib/utils/storage');
		const ssrStorage = module.storage;

		// Should not throw even without localStorage
		expect(() => ssrStorage.set('token', 'test')).not.toThrow();
	});
});
