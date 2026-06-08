import { browser } from '$app/environment';
import * as m from '$lib/i18n/messages-shared';
import { storage } from '$lib/utils/storage';
import { client } from './generated/client.gen';

// Default is same-origin — Caddy proxies /api/* to the backend.
// Override via VITE_API_URL for cross-host dev.
export function getApiUrl(): string {
	return import.meta.env.VITE_API_URL ?? '';
}
export const API_URL = getApiUrl();
export const API_PREFIX = '/api';

export class ApiValidationError extends Error {
	fieldErrors: Record<string, string>;

	constructor(message: string, fieldErrors: Record<string, string>) {
		super(message);
		this.name = 'ApiValidationError';
		this.fieldErrors = fieldErrors;
	}
}

export function extractFieldErrors(detail: unknown): Record<string, string> {
	if (!Array.isArray(detail)) return {};
	const result: Record<string, string> = {};
	for (const entry of detail) {
		if (!entry || typeof entry !== 'object') continue;
		const entryObj = entry as Record<string, unknown>;
		const loc = entryObj.loc;
		const msg = entryObj.msg ?? entryObj.message;
		if (!Array.isArray(loc) || typeof msg !== 'string') continue;
		// `loc` is typically ["body", "field_name"] for request-body errors.
		const fieldSegments = loc.filter((s) => typeof s === 'string' && s !== 'body') as string[];
		if (fieldSegments.length === 0) continue;
		const field = fieldSegments[fieldSegments.length - 1];
		if (result[field]) continue; // keep first error per field
		result[field] = msg.replace(/^Value error,\s*/, '');
	}
	return result;
}

export function fieldErrorFromMessage(message: string): Record<string, string> {
	const colonIdx = message.indexOf(':');
	if (colonIdx < 0) return {};
	const locPath = message.slice(0, colonIdx).trim();
	const rawMsg = message.slice(colonIdx + 1).trim();
	if (!locPath || !rawMsg) return {};
	const segments = locPath.split('.').filter((s) => s && s !== 'body');
	if (segments.length === 0) return {};
	const field = segments[segments.length - 1];
	return { [field]: rawMsg.replace(/^Value error,\s*/, '') };
}

export function extractErrorMessage(error: unknown, statusCode: number): string {
	if (!error) return m.errors_requestfailed({ code: statusCode });

	const errorObj = typeof error === 'object' && error !== null ? (error as Record<string, unknown>) : null;

	// Our custom format: { error: { message: "..." } }
	if (errorObj?.error && typeof errorObj.error === 'object') {
		const nested = errorObj.error as Record<string, unknown>;
		if (typeof nested.message === 'string') return nested.message;
	}

	// FastAPI standard: { detail: string }
	if (typeof errorObj?.detail === 'string') return errorObj.detail;

	// Pydantic validation errors: { detail: [{ msg: "..." }] }
	if (Array.isArray(errorObj?.detail)) {
		return errorObj.detail
			.map((entry) => {
				if (entry && typeof entry === 'object') {
					const entryObj = entry as Record<string, unknown>;
					const msg = entryObj.msg ?? entryObj.message;
					if (typeof msg === 'string') return msg;
					return JSON.stringify(entryObj);
				}
				return String(entry);
			})
			.join('; ');
	}

	return m.errors_requestfailed({ code: statusCode });
}

export function toApiError(error: unknown, statusCode: number): Error {
	if (statusCode === 422 && error && typeof error === 'object') {
		const errorObj = error as Record<string, unknown>;
		const nested =
			errorObj.error && typeof errorObj.error === 'object' ? (errorObj.error as Record<string, unknown>) : null;

		let fieldErrors: Record<string, string> = {};
		if (nested && Array.isArray(nested.details)) {
			fieldErrors = extractFieldErrors(nested.details);
		}
		if (Object.keys(fieldErrors).length === 0 && nested && typeof nested.message === 'string') {
			fieldErrors = fieldErrorFromMessage(nested.message);
		}
		// Fall back to Pydantic-native `detail` array for completeness.
		if (Object.keys(fieldErrors).length === 0) {
			fieldErrors = extractFieldErrors(errorObj.detail);
		}
		if (Object.keys(fieldErrors).length > 0) {
			return new ApiValidationError(extractErrorMessage(error, statusCode), fieldErrors);
		}
	}
	return new Error(extractErrorMessage(error, statusCode));
}

export function getToken(): string | null {
	return storage.get('token');
}

export function setToken(token: string | null): void {
	if (token) storage.set('token', token);
	else storage.remove('token');
}

// Transient failures worth retrying: gateway/unavailable from a deploy, pod cycle, or dropped connection.
const RETRYABLE_STATUS = new Set([502, 503, 504]);
const IDEMPOTENT_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);
const DEFAULT_MAX_RETRIES = 3;
const DEFAULT_RETRY_BASE_MS = 300;

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export function backoffMs(attempt: number, baseMs: number): number {
	return Math.random() * baseMs * 2 ** attempt;
}

let refreshPromise: Promise<boolean> | null = null;

async function refreshToken(): Promise<boolean> {
	for (let attempt = 0; ; attempt++) {
		try {
			const response = await fetch(`${API_URL}${API_PREFIX}/auth/refresh`, {
				method: 'POST',
				credentials: 'include'
			});
			if (!response.ok) return false;
			const data = await response.json();
			setToken(data.access_token);
			return true;
		} catch {
			if (attempt < DEFAULT_MAX_RETRIES) {
				await sleep(backoffMs(attempt, DEFAULT_RETRY_BASE_MS));
				continue;
			}
			return false;
		}
	}
}

export function tryRefresh(): Promise<boolean> {
	if (!refreshPromise) {
		refreshPromise = refreshToken().finally(() => {
			refreshPromise = null;
		});
	}
	return refreshPromise;
}

function withBearer(source: Request, token: string | null): Request {
	if (!token) return source;
	const headers = new Headers(source.headers);
	headers.set('Authorization', `Bearer ${token}`);
	return new Request(source, { headers });
}

export interface AuthFetchDeps {
	getToken: () => string | null;
	setToken: (token: string | null) => void;
	tryRefresh: () => Promise<boolean>;
	fetch?: typeof fetch;
	maxRetries?: number;
	retryBaseMs?: number;
}

export function createAuthFetch(deps: AuthFetchDeps): typeof fetch {
	const networkFetch = deps.fetch ?? globalThis.fetch;
	const maxRetries = deps.maxRetries ?? DEFAULT_MAX_RETRIES;
	const retryBaseMs = deps.retryBaseMs ?? DEFAULT_RETRY_BASE_MS;

	async function fetchResilient(request: Request): Promise<Response> {
		const canRetry = IDEMPOTENT_METHODS.has(request.method.toUpperCase());
		for (let attempt = 0; ; attempt++) {
			try {
				const response = await networkFetch(request.clone());
				if (canRetry && attempt < maxRetries && RETRYABLE_STATUS.has(response.status)) {
					await sleep(backoffMs(attempt, retryBaseMs));
					continue;
				}
				return response;
			} catch (err) {
				if (canRetry && attempt < maxRetries) {
					await sleep(backoffMs(attempt, retryBaseMs));
					continue;
				}
				throw err;
			}
		}
	}

	return async (input, init) => {
		const baseRequest = input instanceof Request ? input : new Request(input, init);
		const { pathname } = new URL(baseRequest.url);

		const retryable = baseRequest.clone();
		const response = await fetchResilient(withBearer(baseRequest, deps.getToken()));

		if (response.status !== 401) return response;

		// Auth endpoints must never trigger another refresh — that loops.
		if (pathname.startsWith('/api/auth/')) {
			deps.setToken(null);
			return response;
		}

		const refreshed = await deps.tryRefresh();
		if (!refreshed) {
			deps.setToken(null);
			return response;
		}

		const retryResponse = await fetchResilient(withBearer(retryable, deps.getToken()));
		if (retryResponse.status === 401) deps.setToken(null);
		return retryResponse;
	};
}

const authFetch = createAuthFetch({ getToken, setToken, tryRefresh });

client.setConfig({
	baseUrl: API_URL,
	fetch: authFetch,
	credentials: 'include',
	throwOnError: true
});

client.interceptors.error.use((error, response) => {
	if (!response) return error instanceof Error ? error : new Error(String(error));

	if (response.status === 401) return new Error('Session expired');

	return toApiError(error, response.status);
});

export function getPlaygroundWebSocketUrl(type: 'web-call' | 'chat', assistantId: string): string {
	const baseUrl = API_URL || (browser ? window.location.origin : '');
	const wsBase = baseUrl.replace(/^http/, 'ws');
	return `${wsBase}${API_PREFIX}/playground/${type}?assistant_id=${assistantId}`;
}

export function getListenWebSocketUrl(callId: string): string {
	const baseUrl = API_URL || (browser ? window.location.origin : '');
	const wsBase = baseUrl.replace(/^http/, 'ws');
	return `${wsBase}${API_PREFIX}/live/ws/listen/${callId}`;
}

export type * from './generated/types.gen';
