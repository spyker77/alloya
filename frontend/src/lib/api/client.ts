import { browser } from '$app/environment';
import * as m from '$lib/i18n/messages-shared';
import { client } from './generated/client.gen';
import { getValidToken, refresh } from './session';
import {
	backoffMs,
	sleep,
	RETRYABLE_STATUS,
	IDEMPOTENT_METHODS,
	DEFAULT_MAX_RETRIES,
	DEFAULT_RETRY_BASE_MS
} from './retry';

export { getActiveWorkspaceId, getToken, setToken, tryRefresh, getValidToken } from './session';
export { backoffMs } from './retry';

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

export class SessionExpiredError extends Error {
	constructor(message: string) {
		super(message);
		this.name = 'SessionExpiredError';
	}
}

function fallbackMessage(statusCode: number): string {
	if (RETRYABLE_STATUS.has(statusCode)) return m.errors_serviceunavailable();
	if (statusCode === 401) return m.auth_sessionexpired();
	return m.errors_requestfailed({ code: statusCode });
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
	if (!error) return fallbackMessage(statusCode);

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

	return fallbackMessage(statusCode);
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

function withBearer(source: Request, token: string | null): Request {
	if (!token) return source;
	const headers = new Headers(source.headers);
	headers.set('Authorization', `Bearer ${token}`);
	return new Request(source, { headers });
}

export interface AuthFetchDeps {
	getValidToken: () => Promise<string | null>;
	refresh: () => Promise<boolean>;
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
		const response = await fetchResilient(withBearer(baseRequest, await deps.getValidToken()));

		if (response.status !== 401) return response;

		// Auth endpoints must never trigger another refresh — that loops.
		if (pathname.startsWith('/api/auth/')) return response;

		const refreshed = await deps.refresh();
		if (!refreshed) return response;

		return fetchResilient(withBearer(retryable, await deps.getValidToken()));
	};
}

const authFetch = createAuthFetch({ getValidToken, refresh });

client.setConfig({
	baseUrl: API_URL,
	fetch: authFetch,
	credentials: 'include',
	throwOnError: true
});

client.interceptors.error.use((error, response) => {
	if (!response) return error instanceof Error ? error : new Error(String(error));

	if (response.status === 401) return new SessionExpiredError(extractErrorMessage(error, response.status));

	return toApiError(error, response.status);
});

function webSocketBase(): string {
	const baseUrl = API_URL || (browser ? window.location.origin : '');
	return `${baseUrl.replace(/^http/, 'ws')}${API_PREFIX}`;
}

export function getPlaygroundWebSocketUrl(assistantId: string): string {
	return `${webSocketBase()}/playground/web-call?assistant_id=${assistantId}`;
}

export function getLiveWebSocketUrl(): string {
	return `${webSocketBase()}/live/ws`;
}

export function getListenWebSocketUrl(callId: string): string {
	return `${webSocketBase()}/live/ws/listen/${callId}`;
}

export type * from './generated/types.gen';
