import { browser } from '$app/environment';
import { getToken, setToken } from '$lib/api/client';
import { getMyProfile, login as apiLogin, logout as apiLogout, register as apiRegister } from '$lib/api/generated';
import type { UserResponse } from '$lib/api/generated';

interface AuthState {
	user: UserResponse | null;
	isAuthenticated: boolean;
	isLoading: boolean;
	sessionExpired: boolean;
}

// Module-level state is shared across SSR requests — keep mutators client-only or `browser`-guarded.
const state = $state<AuthState>({
	user: null,
	isAuthenticated: false,
	isLoading: true,
	sessionExpired: false
});

function setAuthenticated(user: UserResponse) {
	state.user = user;
	state.isAuthenticated = true;
	state.isLoading = false;
	state.sessionExpired = false;
}

function setAnonymous(sessionExpired = false) {
	state.user = null;
	state.isAuthenticated = false;
	state.isLoading = false;
	state.sessionExpired = sessionExpired;
}

async function init() {
	if (!browser) return;

	const token = getToken();
	if (!token) {
		setAnonymous();
		return;
	}

	// Optimistic: a stored token means almost-certainly logged in. Flip now so the prerendered
	// logged-out CTA doesn't linger for the getMyProfile round-trip; downgrade below only if it fails.
	state.isAuthenticated = true;

	try {
		const user = await getMyProfile({ throwOnError: true });
		setAuthenticated(user);
	} catch (err) {
		setToken(null);
		const expired = err instanceof Error && err.message === 'Session expired';
		setAnonymous(expired);
	}
}

async function login(email: string, password: string) {
	const response = await apiLogin({ body: { email, password }, throwOnError: true });
	setToken(response.access_token);
	setAuthenticated(response.user);
}

async function register(
	email: string,
	password: string,
	name: string | undefined,
	inviteCode: string | undefined,
	pdConsent: boolean,
	marketingConsent: boolean
) {
	const response = await apiRegister({
		body: {
			email,
			password,
			name,
			invite_code: inviteCode,
			pd_consent: pdConsent,
			marketing_consent: marketingConsent
		},
		throwOnError: true
	});
	setToken(response.access_token);
	setAuthenticated(response.user);
}

async function logout() {
	// Best-effort: clear HttpOnly refresh cookie server-side, but proceed regardless.
	try {
		await apiLogout({ throwOnError: true });
	} catch {
		// ignore
	}
	setToken(null);
	setAnonymous();
}

function setUser(user: UserResponse) {
	state.user = user;
}

function getUser(): UserResponse | null {
	return state.user;
}

function activeMembership() {
	return state.user?.memberships?.[0] ?? null;
}

export const auth = {
	get state() {
		return state;
	},
	get activeWorkspaceId() {
		return activeMembership()?.workspace.id ?? null;
	},
	get activeRole() {
		return activeMembership()?.role ?? null;
	},
	init,
	login,
	register,
	logout,
	setUser,
	getUser
};
