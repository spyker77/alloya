import { browser } from '$app/environment';
import { getActiveWorkspaceId, getToken, setToken, SessionExpiredError } from '$lib/api/client';
import {
	createWorkspace as apiCreateWorkspace,
	getMyProfile,
	joinWorkspace as apiJoinWorkspace,
	login as apiLogin,
	logout as apiLogout,
	register as apiRegister
} from '$lib/api/generated';
import type { UserResponse } from '$lib/api/generated';
import { clearAttribution, getRegistrationAttribution } from '$lib/utils/attribution';
import { reachGoal, MetrikaGoal } from '$lib/utils/metrika';

export type AuthStatus = 'loading' | 'authenticated' | 'onboarding' | 'anonymous' | 'expired' | 'unreachable';

interface AuthState {
	user: UserResponse | null;
	status: AuthStatus;
	activeWorkspaceId: string | null;
}

// Module-level state is shared across SSR requests — keep mutators client-only or `browser`-guarded.
const state = $state<AuthState>({
	user: null,
	status: 'loading',
	activeWorkspaceId: null
});

const stateView = {
	get user() {
		return state.user;
	},
	get status() {
		return state.status;
	},
	get isAuthenticated() {
		return state.status === 'authenticated' || state.status === 'onboarding';
	},
	get hasWorkspace() {
		return state.status === 'authenticated';
	},
	get needsWorkspace() {
		return state.status === 'onboarding';
	},
	get isLoading() {
		return state.status === 'loading';
	},
	get sessionExpired() {
		return state.status === 'expired';
	},
	get isUnreachable() {
		return state.status === 'unreachable';
	}
};

function setAuthenticated(user: UserResponse, activeWorkspaceId: string | null = getActiveWorkspaceId()) {
	state.user = user;
	state.activeWorkspaceId = activeWorkspaceId;
	if (activeWorkspaceId === null) {
		state.status = 'onboarding';
		return;
	}
	if (user.memberships.some((membership) => membership.workspace.id === activeWorkspaceId)) {
		state.status = 'authenticated';
		return;
	}
	setToken(null);
	clearUser('expired');
}

function clearUser(status: AuthStatus) {
	state.user = null;
	state.status = status;
	state.activeWorkspaceId = null;
}

async function init() {
	if (!browser) return;

	const token = getToken();
	if (!token) {
		clearUser('anonymous');
		return;
	}

	try {
		setAuthenticated(await getMyProfile({ throwOnError: true }), getActiveWorkspaceId(token));
	} catch (err) {
		if (err instanceof SessionExpiredError) {
			expire();
		} else {
			clearUser('unreachable');
		}
	}
}

async function refreshUser() {
	if (!browser || !state.user) return;
	setAuthenticated(await getMyProfile({ throwOnError: true }));
}

async function retryInit() {
	state.status = 'loading';
	await init();
}

function expire() {
	setToken(null);
	clearUser('expired');
}

async function login(email: string, password: string) {
	const response = await apiLogin({ body: { email, password }, throwOnError: true });
	setToken(response.access_token);
	setAuthenticated(response.user, response.active_workspace_id);
}

type RegisterInput = {
	email: string;
	password: string;
	name?: string;
	inviteCode?: string;
	referralCode?: string;
	pdConsent: boolean;
	marketingConsent: boolean;
	faxNumber: string;
	renderedAtMs: number | undefined;
};

async function register(input: RegisterInput) {
	const response = await apiRegister({
		body: {
			email: input.email,
			password: input.password,
			name: input.name,
			invite_code: input.inviteCode,
			referral_code: input.referralCode,
			// First-touch ad attribution (yclid/UTM/ClientID) — read here so callers never thread it through.
			attribution: getRegistrationAttribution() ?? undefined,
			pd_consent: input.pdConsent,
			marketing_consent: input.marketingConsent,
			fax_number: input.faxNumber,
			rendered_at_ms: input.renderedAtMs
		},
		throwOnError: true
	});
	clearAttribution(); // consumed — a future second workspace shouldn't inherit this ad click
	reachGoal(MetrikaGoal.Registration);
	setToken(response.access_token);
	setAuthenticated(response.user, response.active_workspace_id);
}

async function joinWorkspace(code: string) {
	const response = await apiJoinWorkspace({ body: { code }, throwOnError: true });
	setToken(response.access_token);
	setAuthenticated(response.user, response.active_workspace_id);
}

async function createWorkspace(name: string) {
	const response = await apiCreateWorkspace({ body: { name }, throwOnError: true });
	setToken(response.access_token);
	setAuthenticated(response.user, response.active_workspace_id);
}

async function logout() {
	// Best-effort: clear HttpOnly refresh cookie server-side, but proceed regardless.
	try {
		await apiLogout({ throwOnError: true });
	} catch {
		// ignore
	}
	setToken(null);
	clearUser('anonymous');
}

function setUser(user: UserResponse) {
	setAuthenticated(user);
}

function getUser(): UserResponse | null {
	return state.user;
}

function activeMembership() {
	return state.user?.memberships.find((membership) => membership.workspace.id === state.activeWorkspaceId) ?? null;
}

export const auth = {
	get state() {
		return stateView;
	},
	get activeWorkspaceId() {
		return state.activeWorkspaceId;
	},
	get activeRole() {
		return activeMembership()?.role ?? null;
	},
	init,
	retryInit,
	expire,
	login,
	register,
	joinWorkspace,
	createWorkspace,
	logout,
	setUser,
	getUser,
	refreshUser
};
