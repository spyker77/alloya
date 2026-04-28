import { describe, it, expect, beforeEach, vi } from 'vitest';
import { createMockUser } from '../../setup';

// Mock $app/environment
vi.mock('$app/environment', () => ({
	browser: true
}));

// Mock $app/navigation
vi.mock('$app/navigation', () => ({
	goto: vi.fn()
}));

const mockUser = createMockUser({
	id: 'user-123',
	email: 'test@example.com',
	name: 'Test User',
	last_login_at: null,
	test_call_number: null
});

// Token helpers live in the client module (storage-backed). ``tryRefresh``
// is not exported — it's driven internally by ``authFetch`` on 401 — so
// we don't mock or assert on it here.
const mockGetToken = vi.fn();
const mockSetToken = vi.fn();
vi.mock('$lib/api/client', async () => {
	const actual = await vi.importActual<typeof import('$lib/api/client')>('$lib/api/client');
	return {
		...actual,
		getToken: mockGetToken,
		setToken: mockSetToken
	};
});

// The auth store consumes the generated SDK for the actual network calls.
// Stub each method so tests can drive the store's state transitions.
const mockLogin = vi.fn();
const mockRegister = vi.fn();
const mockLogout = vi.fn();
const mockGetMyProfile = vi.fn();
vi.mock('$lib/api/generated', () => ({
	login: mockLogin,
	register: mockRegister,
	logout: mockLogout,
	getMyProfile: mockGetMyProfile
}));

describe('auth store', () => {
	let auth: Awaited<typeof import('$lib/stores/auth.svelte')>['auth'];

	beforeEach(async () => {
		vi.resetModules();
		mockGetToken.mockReset();
		mockSetToken.mockReset();
		mockLogin.mockReset();
		mockRegister.mockReset();
		mockLogout.mockReset();
		mockGetMyProfile.mockReset();

		// Default mocks
		mockGetToken.mockReturnValue(null);
		mockGetMyProfile.mockResolvedValue(mockUser);
		mockLogin.mockResolvedValue({ access_token: 'new-token', user: mockUser });
		mockRegister.mockResolvedValue({ access_token: 'new-token', user: mockUser });
		mockLogout.mockResolvedValue(undefined);

		// Re-import to get fresh store (module-level singleton requires this)
		const module = await import('$lib/stores/auth.svelte');
		auth = module.auth;
	});

	describe('initial state', () => {
		it('starts with loading state', () => {
			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(true);
			expect(auth.state.sessionExpired).toBe(false);
		});
	});

	describe('init', () => {
		it('sets unauthenticated state when no token exists', async () => {
			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
		});

		it('fetches user and sets authenticated state when token exists', async () => {
			mockGetToken.mockReturnValue('existing-token');

			await auth.init();

			expect(auth.state.user).toEqual(mockUser);
			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockGetMyProfile).toHaveBeenCalled();
		});

		it('sets sessionExpired when token exists but getMyProfile fails with "Session expired"', async () => {
			mockGetToken.mockReturnValue('invalid-token');
			mockGetMyProfile.mockRejectedValue(new Error('Session expired'));

			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(true);
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});

		it('does not set sessionExpired on network or server errors', async () => {
			mockGetToken.mockReturnValue('valid-token');
			mockGetMyProfile.mockRejectedValue(new Error('Failed to fetch'));

			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});

		it('does not set sessionExpired when no token exists (anonymous visitor)', async () => {
			mockGetToken.mockReturnValue(null);

			await auth.init();

			expect(auth.state.sessionExpired).toBe(false);
			expect(auth.state.isAuthenticated).toBe(false);
		});

		it('skips the profile fetch entirely when no token exists', async () => {
			mockGetToken.mockReturnValue(null);

			await auth.init();

			expect(mockGetMyProfile).not.toHaveBeenCalled();
		});
	});

	describe('login', () => {
		it('sets authenticated state on successful login', async () => {
			await auth.login('test@example.com', 'password123');

			expect(auth.state.user).toEqual(mockUser);
			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockLogin).toHaveBeenCalledWith({
				body: { email: 'test@example.com', password: 'password123' },
				throwOnError: true
			});
			expect(mockSetToken).toHaveBeenCalledWith('new-token');
		});

		it('resets sessionExpired on successful login', async () => {
			// Simulate expired session first
			mockGetToken.mockReturnValue('old-token');
			mockGetMyProfile.mockRejectedValue(new Error('Session expired'));
			await auth.init();
			expect(auth.state.sessionExpired).toBe(true);

			// Now login should clear it
			mockGetMyProfile.mockResolvedValue(mockUser);
			await auth.login('test@example.com', 'password123');
			expect(auth.state.sessionExpired).toBe(false);
		});

		it('propagates error on failed login', async () => {
			mockLogin.mockRejectedValue(new Error('Invalid credentials'));

			await expect(auth.login('test@example.com', 'wrong')).rejects.toThrow('Invalid credentials');
			expect(auth.state.isAuthenticated).toBe(false);
		});
	});

	describe('register', () => {
		it('sets authenticated state on successful registration', async () => {
			await auth.register('test@example.com', 'password123', 'Test User');

			expect(auth.state.user).toEqual(mockUser);
			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockRegister).toHaveBeenCalledWith({
				body: { email: 'test@example.com', password: 'password123', name: 'Test User', invite_code: undefined },
				throwOnError: true
			});
			expect(mockSetToken).toHaveBeenCalledWith('new-token');
		});

		it('passes invite code when provided', async () => {
			await auth.register('test@example.com', 'password123', 'Test User', 'INVITE123');

			expect(mockRegister).toHaveBeenCalledWith({
				body: { email: 'test@example.com', password: 'password123', name: 'Test User', invite_code: 'INVITE123' },
				throwOnError: true
			});
		});

		it('propagates error on failed registration', async () => {
			mockRegister.mockRejectedValue(new Error('Email already exists'));

			await expect(auth.register('test@example.com', 'password123')).rejects.toThrow('Email already exists');
		});
	});

	describe('logout', () => {
		it('clears state and calls logout endpoint', async () => {
			await auth.login('test@example.com', 'password');
			await auth.logout();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockLogout).toHaveBeenCalled();
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});

		it('resets sessionExpired on logout', async () => {
			// Simulate expired session first
			mockGetToken.mockReturnValue('old-token');
			mockGetMyProfile.mockRejectedValue(new Error('Session expired'));
			await auth.init();
			expect(auth.state.sessionExpired).toBe(true);

			// Logout should clear it
			mockGetMyProfile.mockResolvedValue(mockUser);
			await auth.logout();
			expect(auth.state.sessionExpired).toBe(false);
		});

		it('swallows errors from the logout endpoint (best-effort)', async () => {
			await auth.login('test@example.com', 'password');
			mockLogout.mockRejectedValue(new Error('Network error'));

			// Unlike the legacy client, logout now treats the network call
			// as best-effort: local state is cleared even if the server
			// request fails. This matches the old ``try/catch`` swallow
			// that lived inside ``withAuth.logout``.
			await expect(auth.logout()).resolves.toBeUndefined();
			expect(auth.state.isAuthenticated).toBe(false);
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});
	});

	describe('setUser', () => {
		it('updates user in state', async () => {
			await auth.login('test@example.com', 'password');

			const updatedUser = createMockUser({ ...mockUser, name: 'Updated Name' });
			auth.setUser(updatedUser);

			expect(auth.state.user?.name).toBe('Updated Name');
		});
	});

	describe('getUser', () => {
		it('returns null when not authenticated', () => {
			expect(auth.getUser()).toBe(null);
		});

		it('returns current user when authenticated', async () => {
			await auth.login('test@example.com', 'password');

			expect(auth.getUser()).toEqual(mockUser);
		});
	});
});
