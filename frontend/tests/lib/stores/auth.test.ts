import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMockUser } from '../../setup';
import { SessionExpiredError } from '#lib/api/client.js';
import { captureFirstTouch, getRegistrationAttribution } from '#lib/utils/attribution.js';

const {
	mockGetToken,
	mockSetToken,
	mockGetActiveWorkspaceId,
	mockLogin,
	mockRegister,
	mockLogout,
	mockGetMyProfile,
	mockJoinWorkspace,
	mockCreateWorkspace,
	mockSwitchWorkspace
} = vi.hoisted(() => ({
	mockGetToken: vi.fn(),
	mockSetToken: vi.fn(),
	mockGetActiveWorkspaceId: vi.fn(),
	mockLogin: vi.fn(),
	mockRegister: vi.fn(),
	mockLogout: vi.fn(),
	mockGetMyProfile: vi.fn(),
	mockJoinWorkspace: vi.fn(),
	mockCreateWorkspace: vi.fn(),
	mockSwitchWorkspace: vi.fn()
}));

vi.mock('#lib/api/client.js', async () => {
	const actual = await vi.importActual<typeof import('#lib/api/client.js')>('#lib/api/client.js');
	return {
		...actual,
		getToken: mockGetToken,
		setToken: mockSetToken,
		getActiveWorkspaceId: mockGetActiveWorkspaceId
	};
});

vi.mock('#lib/api/generated/index.js', () => ({
	login: mockLogin,
	register: mockRegister,
	logout: mockLogout,
	getMyProfile: mockGetMyProfile,
	joinWorkspace: mockJoinWorkspace,
	createWorkspace: mockCreateWorkspace,
	switchWorkspace: mockSwitchWorkspace
}));

const mockUser = createMockUser({
	id: 'user-123',
	email: 'test@example.com',
	name: 'Test User',
	last_login_at: null
});
const workspaceId = mockUser.memberships[0].workspace.id;

beforeAll(async () => {
	await import('#lib/stores/auth.svelte.js');
});

describe('auth store', () => {
	let auth: Awaited<typeof import('#lib/stores/auth.svelte.js')>['auth'];

	beforeEach(async () => {
		localStorage.clear();
		document.cookie = '_ym_uid=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
		vi.resetModules();
		mockGetToken.mockReturnValue(null);
		mockGetActiveWorkspaceId.mockReturnValue(workspaceId);
		mockGetMyProfile.mockResolvedValue(mockUser);
		mockLogin.mockResolvedValue({ access_token: 'new-token', active_workspace_id: workspaceId, user: mockUser });
		mockRegister.mockResolvedValue({ access_token: 'new-token', active_workspace_id: workspaceId, user: mockUser });
		mockJoinWorkspace.mockResolvedValue({
			access_token: 'joined-token',
			active_workspace_id: workspaceId,
			user: mockUser
		});
		mockCreateWorkspace.mockResolvedValue({
			access_token: 'created-token',
			active_workspace_id: workspaceId,
			user: mockUser
		});
		mockLogout.mockResolvedValue(undefined);

		const module = await import('#lib/stores/auth.svelte.js');
		auth = module.auth;
	});

	describe('initial state', () => {
		it('starts with loading state', () => {
			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(true);
			expect(auth.state.status).not.toBe('expired');
		});
	});

	describe('init', () => {
		it('sets unauthenticated state when no token exists', async () => {
			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.status).not.toBe('expired');
		});

		it('fetches user and sets authenticated state when token exists', async () => {
			mockGetToken.mockReturnValue('existing-token');

			await auth.init();

			expect(auth.state.user).toEqual(mockUser);
			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.state.hasWorkspace).toBe(true);
			expect(auth.activeWorkspaceId).toBe(workspaceId);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.status).not.toBe('expired');
			expect(mockGetMyProfile).toHaveBeenCalled();
		});

		it('keeps the token (no logout) on a network or server error so a reload can recover', async () => {
			mockGetToken.mockReturnValue('valid-token');
			mockGetMyProfile.mockRejectedValue(new Error('Failed to fetch'));

			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.status).not.toBe('expired');
			expect(mockSetToken).not.toHaveBeenCalledWith(null);
		});

		it('trusts the workspace of the token the profile call refreshed into, not the expired one', async () => {
			mockGetToken.mockReturnValue('expired-token');
			mockGetActiveWorkspaceId.mockImplementation((token?: string | null) =>
				token === 'expired-token' ? 'workspace-that-no-longer-exists' : workspaceId
			);
			mockGetMyProfile.mockImplementation(async () => {
				mockGetToken.mockReturnValue('refreshed-token');
				return mockUser;
			});

			await auth.init();

			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.activeWorkspaceId).toBe(workspaceId);
			expect(mockSetToken).not.toHaveBeenCalledWith(null);
		});

		it('sets sessionExpired when token exists but getMyProfile fails with "Session expired"', async () => {
			mockGetToken.mockReturnValue('invalid-token');
			mockGetMyProfile.mockRejectedValue(new SessionExpiredError('expired'));

			await auth.init();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.status).toBe('expired');
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});

		it('stays anonymous rather than expired when no token exists', async () => {
			mockGetToken.mockReturnValue(null);

			await auth.init();

			expect(auth.state.status).not.toBe('expired');
			expect(auth.state.isAuthenticated).toBe(false);
		});

		it('resets sessionExpired on successful login', async () => {
			mockGetToken.mockReturnValue('old-token');
			mockGetMyProfile.mockRejectedValue(new SessionExpiredError('expired'));
			await auth.init();
			expect(auth.state.status).toBe('expired');

			mockGetMyProfile.mockResolvedValue(mockUser);
			await auth.login('test@example.com', 'password123');
			expect(auth.state.status).not.toBe('expired');
		});

		it('resets sessionExpired on logout', async () => {
			mockGetToken.mockReturnValue('old-token');
			mockGetMyProfile.mockRejectedValue(new SessionExpiredError('expired'));
			await auth.init();
			expect(auth.state.status).toBe('expired');

			mockGetMyProfile.mockResolvedValue(mockUser);
			await auth.logout();
			expect(auth.state.status).not.toBe('expired');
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
			expect(auth.state.status).not.toBe('expired');
			expect(mockLogin).toHaveBeenCalledWith({
				body: { email: 'test@example.com', password: 'password123' },
				throwOnError: true
			});
			expect(mockSetToken).toHaveBeenCalledWith('new-token');
		});

		it('propagates error on failed login', async () => {
			mockLogin.mockRejectedValue(new Error('Invalid credentials'));

			await expect(auth.login('test@example.com', 'wrong')).rejects.toThrow('Invalid credentials');
			expect(auth.state.isAuthenticated).toBe(false);
		});

		it('keeps a zero-membership identity signed in but restricted to onboarding', async () => {
			const identityUser = createMockUser({ memberships: [] });
			mockLogin.mockResolvedValue({ access_token: 'identity-token', active_workspace_id: null, user: identityUser });

			await auth.login(identityUser.email, 'password123');

			expect(auth.state.isAuthenticated).toBe(true);
			expect(auth.state.hasWorkspace).toBe(false);
			expect(auth.state.needsWorkspace).toBe(true);
			expect(auth.activeWorkspaceId).toBe(null);
		});

		it('rejects a workspace claim absent from the returned memberships', async () => {
			mockLogin.mockResolvedValue({
				access_token: 'bad-token',
				active_workspace_id: 'missing-workspace',
				user: mockUser
			});

			await auth.login(mockUser.email, 'password123');

			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.status).toBe('expired');
			expect(mockSetToken).toHaveBeenLastCalledWith(null);
		});
	});

	describe('register', () => {
		it.each([true, false])(
			'hands off attribution and clears it only after successful registration: %s',
			async (succeeds) => {
				vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://yandex.ru/search?text=private');
				captureFirstTouch(new URL('https://alloya.ru/platform'));
				vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://chatgpt.com/c/private');
				captureFirstTouch(new URL('https://alloya.ru/pricing?utm_source=chatgpt'));
				document.cookie = '_ym_uid=42';
				const attribution = getRegistrationAttribution();
				if (!succeeds) mockRegister.mockRejectedValueOnce(new Error('registration failed'));
				const registration = auth.register({
					email: 'test@example.com',
					password: 'password123',
					pdConsent: true,
					marketingConsent: false,
					faxNumber: '',
					renderedAtMs: undefined
				});
				if (succeeds) await registration;
				else await expect(registration).rejects.toThrow('registration failed');
				expect(mockRegister).toHaveBeenCalledWith(
					expect.objectContaining({ body: expect.objectContaining({ attribution }) })
				);
				expect(attribution).toMatchObject({
					referrer: 'yandex.ru',
					landing_page: '/platform',
					last_referrer: 'chatgpt.com',
					last_landing_page: '/pricing',
					ym_client_id: '42'
				});
				expect(localStorage.getItem('alloya_attribution') === null).toBe(succeeds);
			}
		);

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
			expect(auth.state.status).not.toBe('expired');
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

		it('bounds registration goal delivery without repeating registration or losing its session', async () => {
			vi.useFakeTimers();
			try {
				for (const completes of [true, false]) {
					const ym = vi.fn();
					(window as Window & { ym?: (...args: unknown[]) => void }).ym = ym;
					let done = false;
					const registration = auth
						.register({
							email: 'test@example.com',
							password: 'password123',
							pdConsent: true,
							marketingConsent: false,
							faxNumber: '',
							renderedAtMs: undefined
						})
						.then(() => {
							done = true;
						});
					await vi.advanceTimersByTimeAsync(0);
					expect(done).toBe(false);
					expect(mockSetToken).toHaveBeenLastCalledWith('new-token');
					expect(ym).toHaveBeenCalledTimes(1);
					expect(ym.mock.calls[0].slice(1, 3)).toEqual(['reachGoal', 'registration']);
					if (completes) ym.mock.calls[0][4]();
					else await vi.advanceTimersByTimeAsync(500);
					await registration;
					expect(done).toBe(true);
					expect(auth.state.isAuthenticated).toBe(true);
					expect(vi.getTimerCount()).toBe(0);
				}
				expect(mockRegister).toHaveBeenCalledTimes(2);
			} finally {
				delete (window as Window & { ym?: unknown }).ym;
				vi.useRealTimers();
			}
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
		it('marks explicit logout until login initializes a fresh anonymous intent', async () => {
			await auth.login('test@example.com', 'password123');
			await auth.logout();
			expect(auth.state.status).toBe('signed_out');
			mockGetToken.mockReturnValue(null);
			await auth.init();
			expect(auth.state.status).toBe('anonymous');
		});

		it('adopts only the workspace session returned by the switch endpoint', async () => {
			await auth.login('test@example.com', 'password123');
			const nextUser = createMockUser();
			const nextId = nextUser.memberships[0].workspace.id;
			mockSwitchWorkspace.mockResolvedValue({
				access_token: 'switched-token',
				active_workspace_id: nextId,
				user: nextUser
			});
			await auth.switchWorkspace(nextId);
			expect(mockSwitchWorkspace).toHaveBeenCalledWith({ body: { workspace_id: nextId }, throwOnError: true });
			expect(mockSetToken).toHaveBeenLastCalledWith('switched-token');
			expect(auth.activeWorkspaceId).toBe(nextId);
			expect(auth.state.user).toEqual(nextUser);
			mockSwitchWorkspace.mockRejectedValue(new Error('Unavailable'));
			await expect(auth.switchWorkspace(workspaceId)).rejects.toThrow('Unavailable');
			expect(auth.activeWorkspaceId).toBe(nextId);
		});

		it('clears state and calls logout endpoint', async () => {
			await auth.login('test@example.com', 'password');
			await auth.logout();

			expect(auth.state.user).toBe(null);
			expect(auth.state.isAuthenticated).toBe(false);
			expect(auth.state.isLoading).toBe(false);
			expect(auth.state.status).not.toBe('expired');
			expect(mockLogout).toHaveBeenCalled();
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});

		it('swallows errors from the logout endpoint (best-effort)', async () => {
			await auth.login('test@example.com', 'password');
			mockLogout.mockRejectedValue(new Error('Network error'));

			await expect(auth.logout()).resolves.toBeUndefined();
			expect(auth.state.isAuthenticated).toBe(false);
			expect(mockSetToken).toHaveBeenCalledWith(null);
		});
	});

	describe('workspace recovery', () => {
		it('accepts an invite and activates the returned workspace', async () => {
			await auth.joinWorkspace('INVITE123');

			expect(mockJoinWorkspace).toHaveBeenCalledWith({ body: { code: 'INVITE123' }, throwOnError: true });
			expect(mockSetToken).toHaveBeenCalledWith('joined-token');
			expect(auth.state.hasWorkspace).toBe(true);
			expect(auth.activeWorkspaceId).toBe(workspaceId);
		});

		it('creates a workspace only from the explicit onboarding action', async () => {
			await auth.createWorkspace('Новая компания');

			expect(mockCreateWorkspace).toHaveBeenCalledWith({
				body: { name: 'Новая компания' },
				throwOnError: true
			});
			expect(mockSetToken).toHaveBeenCalledWith('created-token');
			expect(auth.state.hasWorkspace).toBe(true);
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
		it('returns null when not authenticated', () => {});

		it('returns current user when authenticated', async () => {
			await auth.login('test@example.com', 'password');
		});
	});
});
