import { browser } from '$app/env';

import { getActiveWorkspaceId, getToken, setToken, SessionExpiredError } from '#lib/api/client.js';

import {
	createWorkspace as apiCreateWorkspace,
	getMyProfile,
	joinWorkspace as apiJoinWorkspace,
	login as apiLogin,
	logout as apiLogout,
	register as apiRegister,
	switchWorkspace as apiSwitchWorkspace
} from '#lib/api/generated/index.js';
import type { UserResponse } from '#lib/api/generated/index.js';
import { clearAttribution, getRegistrationAttribution } from '#lib/utils/attribution.js';
import { reachGoal, MetrikaGoal } from '#lib/utils/metrika.js';

const REGISTRATION_GOAL_TIMEOUT_MS = 500;

export type AuthStatus =
	'loading' | 'authenticated' | 'onboarding' | 'anonymous' | 'signed_out' | 'expired' | 'unreachable';

interface AuthState {
	user: UserResponse | null;
	status: AuthStatus;
	activeWorkspaceId: string | null;
}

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
		setAuthenticated(await getMyProfile({ throwOnError: true }));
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
			attribution: getRegistrationAttribution() ?? undefined,
			pd_consent: input.pdConsent,
			marketing_consent: input.marketingConsent,
			fax_number: input.faxNumber,
			rendered_at_ms: input.renderedAtMs
		},
		throwOnError: true
	});
	clearAttribution();
	setToken(response.access_token);
	setAuthenticated(response.user, response.active_workspace_id);
	await new Promise<void>((resolve) => {
		const timeout = setTimeout(resolve, REGISTRATION_GOAL_TIMEOUT_MS);
		reachGoal(MetrikaGoal.Registration, () => {
			clearTimeout(timeout);
			resolve();
		});
	});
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

async function switchWorkspace(workspaceId: string) {
	const response = await apiSwitchWorkspace({ body: { workspace_id: workspaceId }, throwOnError: true });
	setToken(response.access_token);
	setAuthenticated(response.user, response.active_workspace_id);
}

async function logout() {
	try {
		await apiLogout({ throwOnError: true });
	} catch {}
	setToken(null);
	clearUser('signed_out');
}

function setUser(user: UserResponse) {
	setAuthenticated(user);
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
	switchWorkspace,
	logout,
	setUser,
	refreshUser
};
