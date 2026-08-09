import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMockUser } from '../../setup';
import { SessionExpiredError } from '$lib/api/client';

const { mockGetToken, mockSetToken, mockLogin, mockRegister, mockLogout, mockGetMyProfile } = vi.hoisted(() => ({
	mockGetToken: vi.fn(),
	mockSetToken: vi.fn(),
	mockLogin: vi.fn(),
	mockRegister: vi.fn(),
	mockLogout: vi.fn(),
	mockGetMyProfile: vi.fn()
}));

vi.mock('$lib/api/client', async () => {
	const actual = await vi.importActual<typeof import('$lib/api/client')>('$lib/api/client');
	return { ...actual, getToken: mockGetToken, setToken: mockSetToken };
});

vi.mock('$lib/api/generated', () => ({
	login: mockLogin,
	register: mockRegister,
	logout: mockLogout,
	getMyProfile: mockGetMyProfile
}));

const mockUser = createMockUser({
	id: 'user-123',
	email: 'test@example.com',
	name: 'Test User',
	last_login_at: null
});

beforeAll(async () => {
	await import('$lib/stores/auth.svelte');
});

describe('auth store', () => {
	let auth: Awaited<typeof import('$lib/stores/auth.svelte')>['auth'];

	beforeEach(async () => {
		vi.resetModules();
		mockGetToken.mockReturnValue(null);
		mockGetMyProfile.mockResolvedValue(mockUser);
		mockLogin.mockResolvedValue({ access_token: 'new-token', user: mockUser });
		mockRegister.mockResolvedValue({ access_token: 'new-token', user: mockUser });
		mockLogout.mockResolvedValue(undefined);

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
			mockGetMyProfile.mockRejectedValue(new SessionExpiredError('expired'));

			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(true);
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});

		it('keeps the token (no logout) on a network or server error so a reload can recover', async () => {
			mockGetToken.mockReturnValue('valid-token');
			mockGetMyProfile.mockRejectedValue(new Error('Failed to fetch'));

			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockSetToken).not.toHaveBeenCalledWith(null);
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
			mockGetToken.mockReturnValue('old-token');
			mockGetMyProfile.mockRejectedValue(new SessionExpiredError('expired'));
			await auth.init();
			expect(auth.state.sessionExpired).toBe(true);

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
			await auth.register({
				email: 'test@example.com',
				password: 'password123',
				name: 'Test User',
				pdConsent: true,
				marketingConsent: false,
				faxNumber: '',
				renderedAtMs: undefined
			});

			expect(auth.state.user).toEqual(mockUser);
			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.sessionExpired).toBe(false);
			expect(mockRegister).toHaveBeenCalledWith({
				body: {
					email: 'test@example.com',
					password: 'password123',
					name: 'Test User',
					invite_code: undefined,
					referral_code: undefined,
					pd_consent: true,
					marketing_consent: false,
					fax_number: '',
					rendered_at_ms: undefined
				},
				throwOnError: true
			});
			expect(mockSetToken).toHaveBeenCalledWith('new-token');
		});

		it('passes invite code when provided', async () => {
			await auth.register({
				email: 'test@example.com',
				password: 'password123',
				name: 'Test User',
				inviteCode: 'INVITE123',
				pdConsent: true,
				marketingConsent: true,
				faxNumber: '',
				renderedAtMs: undefined
			});

			expect(mockRegister).toHaveBeenCalledWith({
				body: {
					email: 'test@example.com',
					password: 'password123',
					name: 'Test User',
					invite_code: 'INVITE123',
					referral_code: undefined,
					pd_consent: true,
					marketing_consent: true,
					fax_number: '',
					rendered_at_ms: undefined
				},
				throwOnError: true
			});
		});

		it('passes referral code (ref) when provided', async () => {
			await auth.register({
				email: 'test@example.com',
				password: 'password123',
				name: 'Test User',
				referralCode: 'PARTNER42',
				pdConsent: true,
				marketingConsent: false,
				faxNumber: '',
				renderedAtMs: undefined
			});

			expect(mockRegister).toHaveBeenCalledWith({
				body: {
					email: 'test@example.com',
					password: 'password123',
					name: 'Test User',
					invite_code: undefined,
					referral_code: 'PARTNER42',
					pd_consent: true,
					marketing_consent: false,
					fax_number: '',
					rendered_at_ms: undefined
				},
				throwOnError: true
			});
		});

		it('propagates error on failed registration', async () => {
			mockRegister.mockRejectedValue(new Error('Email already exists'));

			await expect(
				auth.register({
					email: 'test@example.com',
					password: 'password123',
					pdConsent: true,
					marketingConsent: false,
					faxNumber: '',
					renderedAtMs: undefined
				})
			).rejects.toThrow('Email already exists');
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
			mockGetToken.mockReturnValue('old-token');
			mockGetMyProfile.mockRejectedValue(new SessionExpiredError('expired'));
			await auth.init();
			expect(auth.state.sessionExpired).toBe(true);

			mockGetMyProfile.mockResolvedValue(mockUser);
			await auth.logout();
			expect(auth.state.sessionExpired).toBe(false);
		});

		it('swallows errors from the logout endpoint (best-effort)', async () => {
			await auth.login('test@example.com', 'password');
			mockLogout.mockRejectedValue(new Error('Network error'));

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
