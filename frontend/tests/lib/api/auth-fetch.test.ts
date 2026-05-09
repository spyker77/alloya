import { describe, expect, test as base, vi } from 'vitest';
import type { Mock } from 'vitest';
import { createAuthFetch } from '$lib/api/client';

interface AuthFetchDeps {
	getToken: Mock;
	setToken: Mock;
	tryRefresh: Mock;
	fetch: Mock;
}

interface AuthFetchFixtures {
	deps: AuthFetchDeps;
	authFetch: typeof fetch;
}

const test = base.extend<AuthFetchFixtures>({
	deps: async ({ task: _task }, use: (value: AuthFetchDeps) => Promise<void>) => {
		const deps: AuthFetchDeps = {
			getToken: vi.fn(),
			setToken: vi.fn(),
			tryRefresh: vi.fn(),
			fetch: vi.fn()
		};
		deps.getToken.mockReturnValue(null);
		deps.tryRefresh.mockResolvedValue(false);
		await use(deps);
	},
	authFetch: async ({ deps }, use: (value: typeof fetch) => Promise<void>) => {
		await use(createAuthFetch(deps));
	}
});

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
	describe('Authorization header injection', () => {
		test('adds Bearer header when a token is present', async ({ deps, authFetch }) => {
			deps.getToken.mockReturnValue('access-abc');
			deps.fetch.mockResolvedValue(mockResponse(200));

			await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(await readAuthHeader(deps.fetch)).toBe('Bearer access-abc');
		});

		test('omits Authorization when no token is available', async ({ deps, authFetch }) => {
			deps.fetch.mockResolvedValue(mockResponse(200));

			await authFetch(new Request('https://api.example.com/api/contact'));

			expect(await readAuthHeader(deps.fetch)).toBeNull();
		});
	});

	describe('non-401 responses', () => {
		test('passes the response through without refresh or retry', async ({ deps, authFetch }) => {
			deps.fetch.mockResolvedValue(mockResponse(200, { ok: true }));

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(200);
			expect(deps.tryRefresh).not.toHaveBeenCalled();
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		test('does not trigger refresh on 403, 404, or 500', async ({ deps, authFetch }) => {
			for (const status of [403, 404, 500]) {
				deps.fetch.mockResolvedValueOnce(mockResponse(status));
				await authFetch(new Request('https://api.example.com/api/users/me'));
			}

			expect(deps.tryRefresh).not.toHaveBeenCalled();
		});
	});

	describe('401 on non-auth endpoint', () => {
		test('refreshes, retries with the new token, returns the retry response', async ({ deps, authFetch }) => {
			deps.getToken.mockReturnValueOnce('stale').mockReturnValueOnce('fresh');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(200, { retried: true }));
			deps.tryRefresh.mockResolvedValue(true);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(200);
			expect(deps.tryRefresh).toHaveBeenCalledTimes(1);
			expect(deps.fetch).toHaveBeenCalledTimes(2);
			expect(await readAuthHeader(deps.fetch)).toBe('Bearer fresh');
		});

		test('clears the token and returns the 401 when refresh fails', async ({ deps, authFetch }) => {
			deps.getToken.mockReturnValue('stale');
			deps.fetch.mockResolvedValue(mockResponse(401));

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(401);
			expect(deps.setToken).toHaveBeenCalledWith(null);
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		test('clears the token if the retry itself returns 401', async ({ deps, authFetch }) => {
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
		test('does not trigger refresh and clears the token', async ({ deps, authFetch }) => {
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
		test('replays a POST with JSON body after refresh', async ({ deps, authFetch }) => {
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
			const firstBody = await (deps.fetch.mock.calls[0][0] as Request).text();
			const retryBody = await (deps.fetch.mock.calls[1][0] as Request).text();
			expect(firstBody).toBe('{"name":"Test campaign"}');
			expect(retryBody).toBe('{"name":"Test campaign"}');
		});
	});
});
