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

// Single module-level reactive state bag. Consumers read it as
// ``auth.state.user`` etc., which keeps the rune proxy in the dependency
// chain and stays reactive without any wrapper class.
//
// SSR note: this is shared across concurrent server requests. All mutators
// below are either guarded by ``browser`` (``init``) or only called from
// client-driven flows (login/register/logout run on user clicks, never
// during load). Keep it that way — any server-side write from here would
// leak state between requests. If we ever need per-request auth on the
// server, switch to setContext/getContext populated in a +layout.ts load.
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
	// Clear the HttpOnly refresh cookie server-side. Best-effort — continue
	// with client-side cleanup even if the request fails.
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
