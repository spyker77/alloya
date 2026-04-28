/**
 * Configures the generated ``@hey-api/openapi-ts`` client: bearer-auth +
 * 401 refresh/retry (via ``authFetch``) and the ``ApiValidationError``
 * error transform. Also owns the non-OpenAPI WebSocket URL builders.
 */

import { browser } from '$app/environment';
import * as m from '$lib/i18n/messages';
import { storage } from '$lib/storage';
import { client } from './generated/client.gen';

// Default is same-origin — Caddy proxies /api/* to the backend.
// Override via VITE_API_URL for cross-host dev.
/** @internal Exported for testing only */
export function getApiUrl(): string {
	return import.meta.env.VITE_API_URL ?? '';
}
export const API_URL = getApiUrl();
/** Kept for WebSocket URL helpers that can't be described in OpenAPI. */
export const API_PREFIX = '/api';

// ---------------------------------------------------------------------------
// Errors (shared between the new client and the legacy ``api`` singleton)
// ---------------------------------------------------------------------------

/**
 * Validation error thrown for 422 responses that carry a per-field ``detail``
 * array. Surfaces ``fieldErrors`` so UIs can render messages next to the
 * matching input rather than a single lumped toast.
 */
export class ApiValidationError extends Error {
	fieldErrors: Record<string, string>;

	constructor(message: string, fieldErrors: Record<string, string>) {
		super(message);
		this.name = 'ApiValidationError';
		this.fieldErrors = fieldErrors;
	}
}

/**
 * Parse a Pydantic error list (array of ``{loc, msg}`` entries) into
 * ``{ field: message }``. Keeps the first error per field, strips the
 * leading ``body.`` segment from ``loc``, and drops the ``Value error,``
 * prefix Pydantic adds in front of ``raise ValueError`` messages.
 */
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

/**
 * Parse the backend's single-error ``message`` string (shape:
 * ``"body.inn: Value error, ИНН для ИП..."``) into a ``{field: message}``
 * entry. The backend's validation handler produces this shape when a
 * 422 has exactly one error — it only puts the full Pydantic array into
 * ``details`` when there are multiple.
 *
 * @internal Exported for testing only
 */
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

/**
 * Extract the human-readable message from a parsed error body.
 *
 * Handles three shapes the backend produces:
 *   - Custom: ``{ error: { code, message, request_id } }`` (our preferred shape)
 *   - FastAPI default: ``{ detail: "..." }``
 *   - Pydantic validation: ``{ detail: [{ msg, loc, ... }] }``
 */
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

/**
 * Convert a parsed error body + status code into a typed Error subclass.
 *
 * Handles two 422 shapes the backend produces:
 *   - Multi-field: ``{error: {code: "validation_error", details: [...]}}``
 *   - Single-field: ``{error: {code: "validation_error", message: "body.inn: ..."}}``
 *
 * Returns the typed error rather than throwing so the hey-api error
 * interceptor can propagate it through the global ``throwOnError: true``
 * runtime (which handles the actual throw). Tests call this directly.
 */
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

// ---------------------------------------------------------------------------
// Token management (single source of truth — legacy ``ApiClientBase`` reads
// the same storage key, so both worlds stay in sync)
// ---------------------------------------------------------------------------

/**
 * Read the current access token. SSR-safe via ``$lib/storage`` (returns
 * ``null`` outside the browser).
 */
export function getToken(): string | null {
	return storage.get('token');
}

/** Persist the access token (or clear it when ``null``). */
export function setToken(token: string | null): void {
	if (token) storage.set('token', token);
	else storage.remove('token');
}

// ---------------------------------------------------------------------------
// Refresh (deduplicated)
// ---------------------------------------------------------------------------

let refreshPromise: Promise<boolean> | null = null;

async function refreshToken(): Promise<boolean> {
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
		return false;
	}
}

/**
 * Deduplicated refresh — concurrent callers share the same in-flight promise.
 *
 * Exposed for WebSocket consumers that hit auth failures outside the HTTP
 * pipeline (where ``authFetch`` already handles refresh automatically).
 */
export function tryRefresh(): Promise<boolean> {
	if (!refreshPromise) {
		refreshPromise = refreshToken().finally(() => {
			refreshPromise = null;
		});
	}
	return refreshPromise;
}

// ---------------------------------------------------------------------------
// Custom fetch: Authorization injection + 401 refresh/retry
// ---------------------------------------------------------------------------
//
// We handle auth at the fetch layer rather than via a request interceptor
// because retrying a body-bearing request after token refresh requires a
// preserved body stream. ``request.clone()`` gives us exactly that, but
// only *before* the first fetch consumes the stream — by the time a
// response interceptor runs, it's too late. Owning ``fetch`` lets us
// clone at the right moment.

function withBearer(source: Request, token: string | null): Request {
	if (!token) return source;
	const headers = new Headers(source.headers);
	headers.set('Authorization', `Bearer ${token}`);
	return new Request(source, { headers });
}

/**
 * Dependencies for {@link createAuthFetch}. Declared as a parameter object
 * so tests can inject mocks for each — the production caller wires up the
 * module-level ``getToken`` / ``setToken`` / ``tryRefresh`` and uses
 * ``globalThis.fetch`` as the network transport.
 */
export interface AuthFetchDeps {
	getToken: () => string | null;
	setToken: (token: string | null) => void;
	tryRefresh: () => Promise<boolean>;
	/** Underlying network fetch. Defaults to ``globalThis.fetch`` in production. */
	fetch?: typeof fetch;
}

/**
 * Build a ``fetch``-compatible function that:
 *   1. Injects ``Authorization: Bearer <token>`` when a token is present.
 *   2. Retries exactly once on 401 (non-auth endpoints) after a deduped
 *      refresh via ``tryRefresh``. Body-bearing requests replay
 *      correctly because we clone the Request *before* the first fetch.
 *   3. Clears the token on any unrecoverable auth failure so the next
 *      navigation surfaces the "session expired" flow.
 *
 * Exported as a factory so tests can drive each branch without touching
 * ``$lib/storage`` or the module-level refresh state.
 */
export function createAuthFetch(deps: AuthFetchDeps): typeof fetch {
	const networkFetch = deps.fetch ?? globalThis.fetch;
	return async (input, init) => {
		// hey-api's generated client always calls us with a Request (see
		// ``client.gen.ts`` ``_fetch(request)``), but we defensively
		// handle the ``(url, init)`` shape too — ``fetch`` is polymorphic.
		const baseRequest = input instanceof Request ? input : new Request(input, init);
		const { pathname } = new URL(baseRequest.url);

		// Clone once *before* the first fetch so the body stream is
		// preserved for a potential retry. Safe for all body types
		// (string, FormData, Blob, ReadableStream).
		const retryable = baseRequest.clone();
		const firstAttempt = withBearer(baseRequest, deps.getToken());
		const response = await networkFetch(firstAttempt);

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

		const retryRequest = withBearer(retryable, deps.getToken());
		const retryResponse = await networkFetch(retryRequest);
		if (retryResponse.status === 401) deps.setToken(null);
		return retryResponse;
	};
}

const authFetch = createAuthFetch({ getToken, setToken, tryRefresh });

// ---------------------------------------------------------------------------
// hey-api client configuration
// ---------------------------------------------------------------------------

// Same-origin by default; VITE_API_URL overrides for cross-host setups.
// The generated SDK already prefixes ``/api/...`` in every URL, so baseUrl
// must NOT include the prefix (otherwise we'd get ``/api/api/...``).
client.setConfig({
	baseUrl: API_URL,
	fetch: authFetch,
	// Always forward cookies — the backend's auth flow uses an HttpOnly
	// refresh cookie set by /api/auth/login, consumed by /api/auth/refresh,
	// and cleared by /api/auth/logout. Same-origin would cover the
	// production Caddy setup; 'include' also handles cross-origin dev.
	credentials: 'include',
	// Hardens runtime behavior: non-2xx responses always throw the error
	// produced by the error interceptor, regardless of whether the caller
	// passed ``throwOnError: true`` per call. Callers should still pass
	// ``throwOnError: true`` so the TS return type drops the ``| undefined``.
	throwOnError: true
});

// Fires for non-2xx responses and for fetch exceptions (network errors,
// AbortError). The returned error is re-thrown by the client because
// ``throwOnError: true`` is set globally.
client.interceptors.error.use((error, response) => {
	if (!response) return error instanceof Error ? error : new Error(String(error));

	// 401 that reached here = refresh already failed (see ``authFetch``
	// above) or the endpoint itself was ``/api/auth/*``. Surface as a
	// stable "session expired" message so the auth guard can redirect.
	if (response.status === 401) return new Error('Session expired');

	return toApiError(error, response.status);
});

// ---------------------------------------------------------------------------
// WebSocket URL helpers — not part of the OpenAPI spec
// ---------------------------------------------------------------------------

/** Build the playground WebSocket URL for web-call or chat sessions. */
export function getPlaygroundWebSocketUrl(type: 'web-call' | 'chat', assistantId: string): string {
	const baseUrl = API_URL || (browser ? window.location.origin : '');
	const wsBase = baseUrl.replace(/^http/, 'ws');
	return `${wsBase}${API_PREFIX}/playground/${type}?assistant_id=${assistantId}`;
}

/** Build the live-listen WebSocket URL for an active call. */
export function getListenWebSocketUrl(callId: string): string {
	const baseUrl = API_URL || (browser ? window.location.origin : '');
	const wsBase = baseUrl.replace(/^http/, 'ws');
	return `${wsBase}${API_PREFIX}/live/ws/listen/${callId}`;
}

// ---------------------------------------------------------------------------
// Types re-export
// ---------------------------------------------------------------------------

// All API types (request bodies, response shapes, enums) live in the
// generated output. Consumers that already import types from
// ``$lib/api/client`` keep working via this re-export, but new code should
// import from ``$lib/api/generated`` directly.
export type * from './generated/types.gen';
