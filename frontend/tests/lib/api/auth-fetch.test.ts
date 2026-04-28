import { describe, it, expect, beforeEach, vi } from 'vitest';
import type { Mock } from 'vitest';
import { createAuthFetch } from '$lib/api/client';

// ``createAuthFetch`` is the factory form of the production ``authFetch``
// wired into the generated hey-api client. Testing it with injected
// dependencies lets us drive every branch without touching
// ``$lib/storage`` or the module-level refresh state:
//
//   - Auth header injection (token present / absent)
//   - Pass-through when the response is not a 401
//   - 401 on a non-auth endpoint → refresh → retry with the new token
//   - 401 on a non-auth endpoint, refresh fails → clear token, no retry
//   - 401 on an auth endpoint → no refresh attempt, token cleared
//   - 401 on retry → clear token, surface the 401 to caller
//   - Body-bearing requests replay correctly (clone preserves the stream)

function buildDeps() {
	const getToken = vi.fn();
	const setToken = vi.fn();
	const tryRefresh = vi.fn();
	const fetch = vi.fn();
	return { getToken, setToken, tryRefresh, fetch };
}

function mockResponse(status: number, body: unknown = {}): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { 'Content-Type': 'application/json' }
	});
}

async function readAuthHeader(fetchMock: Mock): Promise<string | null> {
	const request = fetchMock.mock.calls[fetchMock.mock.calls.length - 1][0] as Request;
	return request.headers.get('Authorization');
}

describe('createAuthFetch', () => {
	let deps: ReturnType<typeof buildDeps>;
	let authFetch: typeof fetch;

	beforeEach(() => {
		deps = buildDeps();
		authFetch = createAuthFetch(deps);
		deps.getToken.mockReturnValue(null);
		deps.tryRefresh.mockResolvedValue(false);
	});

	describe('Authorization header injection', () => {
		it('adds Bearer header when a token is present', async () => {
			deps.getToken.mockReturnValue('access-abc');
			deps.fetch.mockResolvedValue(mockResponse(200));

			await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(await readAuthHeader(deps.fetch)).toBe('Bearer access-abc');
		});

		it('omits Authorization when no token is available', async () => {
			deps.getToken.mockReturnValue(null);
			deps.fetch.mockResolvedValue(mockResponse(200));

			await authFetch(new Request('https://api.example.com/api/contact'));

			expect(await readAuthHeader(deps.fetch)).toBeNull();
		});
	});

	describe('non-401 responses', () => {
		it('passes the response through without refresh or retry', async () => {
			const response = mockResponse(200, { ok: true });
			deps.fetch.mockResolvedValue(response);

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(200);
			expect(deps.tryRefresh).not.toHaveBeenCalled();
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		it('does not trigger refresh on 403, 404, or 500', async () => {
			for (const status of [403, 404, 500]) {
				deps.fetch.mockResolvedValueOnce(mockResponse(status));
				await authFetch(new Request('https://api.example.com/api/users/me'));
			}

			expect(deps.tryRefresh).not.toHaveBeenCalled();
		});
	});

	describe('401 on non-auth endpoint', () => {
		it('refreshes, retries with the new token, returns the retry response', async () => {
			deps.getToken.mockReturnValueOnce('stale').mockReturnValueOnce('fresh');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(200, { retried: true }));
			deps.tryRefresh.mockResolvedValue(true);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(200);
			expect(deps.tryRefresh).toHaveBeenCalledTimes(1);
			expect(deps.fetch).toHaveBeenCalledTimes(2);
			// Retry must carry the NEW token (not the stale one)
			expect(await readAuthHeader(deps.fetch)).toBe('Bearer fresh');
		});

		it('clears the token and returns the 401 when refresh fails', async () => {
			deps.getToken.mockReturnValue('stale');
			deps.fetch.mockResolvedValue(mockResponse(401));
			deps.tryRefresh.mockResolvedValue(false);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(401);
			expect(deps.setToken).toHaveBeenCalledWith(null);
			// Refresh attempted; no retry because it failed
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		it('clears the token if the retry itself returns 401', async () => {
			deps.getToken.mockReturnValue('token');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(401));
			deps.tryRefresh.mockResolvedValue(true);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(401);
			expect(deps.setToken).toHaveBeenCalledWith(null);
			expect(deps.fetch).toHaveBeenCalledTimes(2);
		});
	});

	describe('401 on /api/auth/* endpoints', () => {
		it('does not trigger refresh and clears the token', async () => {
			deps.getToken.mockReturnValue('token');
			deps.fetch.mockResolvedValue(mockResponse(401));

			const result = await authFetch(new Request('https://api.example.com/api/auth/login'));

			expect(result.status).toBe(401);
			expect(deps.tryRefresh).not.toHaveBeenCalled();
			expect(deps.setToken).toHaveBeenCalledWith(null);
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});
	});

	describe('body-bearing requests', () => {
		it('replays a POST with JSON body after refresh', async () => {
			deps.getToken.mockReturnValueOnce('stale').mockReturnValueOnce('fresh');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(201, { ok: true }));
			deps.tryRefresh.mockResolvedValue(true);

			const originalRequest = new Request('https://api.example.com/api/campaigns', {
				method: 'POST',
				headers: { 'Content-Type': 'application/json' },
				body: JSON.stringify({ name: 'Test campaign' })
			});

			const result = await authFetch(originalRequest);

			expect(result.status).toBe(201);
			// Both the first request and the retry must carry the body
			const firstBody = await (deps.fetch.mock.calls[0][0] as Request).text();
			const retryBody = await (deps.fetch.mock.calls[1][0] as Request).text();
			expect(firstBody).toBe('{"name":"Test campaign"}');
			expect(retryBody).toBe('{"name":"Test campaign"}');
		});
	});
});
