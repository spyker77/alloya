import type { RefreshResponse } from '$lib/api/generated';
import { storage } from '$lib/utils/storage';
import { RETRYABLE_STATUS, DEFAULT_MAX_RETRIES, DEFAULT_RETRY_BASE_MS, sleep, backoffMs } from './retry';

const API_BASE = import.meta.env.VITE_API_URL ?? '';

const TOKEN_KEY = 'token';
const EXPIRY_LEEWAY_S = 10; // refresh slightly early to avoid expiring mid-flight

export function getToken(): string | null {
	return storage.get(TOKEN_KEY);
}

export function setToken(token: string | null): void {
	if (token) storage.set(TOKEN_KEY, token);
	else storage.remove(TOKEN_KEY);
}

function isExpired(token: string): boolean {
	try {
		const claims = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
		return typeof claims.exp !== 'number' || claims.exp - EXPIRY_LEEWAY_S <= Date.now() / 1000;
	} catch {
		return true;
	}
}

let refreshInFlight: Promise<boolean> | null = null;

export function refresh(): Promise<boolean> {
	refreshInFlight ??= performRefresh().finally(() => {
		refreshInFlight = null;
	});
	return refreshInFlight;
}

async function performRefresh(): Promise<boolean> {
	for (let attempt = 0; ; attempt++) {
		let response: Response;
		try {
			response = await fetch(`${API_BASE}/api/auth/refresh`, { method: 'POST', credentials: 'include' });
		} catch {
			if (attempt < DEFAULT_MAX_RETRIES) {
				await sleep(backoffMs(attempt, DEFAULT_RETRY_BASE_MS));
				continue;
			}
			return false;
		}
		if (response.ok) {
			const data: RefreshResponse = await response.json();
			setToken(data.access_token);
			return true;
		}
		if (response.status === 401 || response.status === 403) {
			setToken(null); // refresh token genuinely invalid/expired/revoked → session is dead
			return false;
		}
		if (RETRYABLE_STATUS.has(response.status) && attempt < DEFAULT_MAX_RETRIES) {
			await sleep(backoffMs(attempt, DEFAULT_RETRY_BASE_MS));
			continue;
		}
		return false;
	}
}

export const tryRefresh = refresh;

export async function getValidToken(): Promise<string | null> {
	const token = getToken();
	if (!token) return null;
	if (!isExpired(token)) return token;
	return (await refresh()) ? getToken() : null;
}
