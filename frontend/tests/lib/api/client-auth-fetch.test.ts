import { describe, expect, test as base, vi } from 'vitest';
import type { Mock } from 'vitest';
import { backoffMs, createAuthFetch } from '#lib/api/client.js';

interface AuthFetchDeps {
	getValidToken: Mock;
	refresh: Mock;
	fetch: Mock;
	retryBaseMs: number;
}

interface AuthFetchFixtures {
	deps: AuthFetchDeps;
	authFetch: typeof fetch;
}

const test = base.extend<AuthFetchFixtures>({
	deps: async ({ task: _task }, use: (value: AuthFetchDeps) => Promise<void>) => {
		const deps: AuthFetchDeps = {
			getValidToken: vi.fn(),
			refresh: vi.fn(),
			fetch: vi.fn(),
			retryBaseMs: 0 // instant retries in tests
		};
		deps.getValidToken.mockResolvedValue(null);
		deps.refresh.mockResolvedValue(false);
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
			deps.getValidToken.mockResolvedValue('access-abc');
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
			expect(deps.refresh).not.toHaveBeenCalled();
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		test('does not trigger refresh on 403, 404, or 500', async ({ deps, authFetch }) => {
			for (const status of [403, 404, 500]) {
				deps.fetch.mockResolvedValueOnce(mockResponse(status));
				await authFetch(new Request('https://api.example.com/api/users/me'));
			}

			expect(deps.refresh).not.toHaveBeenCalled();
		});
	});

	describe('401 on non-auth endpoint', () => {
		test('refreshes, retries with the new token, returns the retry response', async ({ deps, authFetch }) => {
			deps.getValidToken.mockResolvedValueOnce('stale').mockResolvedValueOnce('fresh');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(200, { retried: true }));
			deps.refresh.mockResolvedValue(true);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(200);
			expect(deps.refresh).toHaveBeenCalledTimes(1);
			expect(deps.fetch).toHaveBeenCalledTimes(2);
			expect(await readAuthHeader(deps.fetch)).toBe('Bearer fresh');
		});

		test('returns the 401 when refresh fails (teardown is the refresh’s job, not the wrapper’s)', async ({
			deps,
			authFetch
		}) => {
			deps.getValidToken.mockResolvedValue('stale');
			deps.fetch.mockResolvedValue(mockResponse(401));
			deps.refresh.mockResolvedValue(false);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(401);
			expect(deps.refresh).toHaveBeenCalledTimes(1);
			expect(deps.fetch).toHaveBeenCalledTimes(1); // initial 401, no retry (refresh failed)
		});

		test('a retry that still 401s fails ONLY that request — no session teardown', async ({ deps, authFetch }) => {
			deps.getValidToken.mockResolvedValue('token');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(401));
			deps.refresh.mockResolvedValue(true);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(401); // this request fails…
			expect(deps.fetch).toHaveBeenCalledTimes(2); // …after exactly one retry, no cascade
		});

		test('concurrent 401s never cascade into a logout', async ({ deps, authFetch }) => {
			deps.getValidToken.mockResolvedValue('token');
			deps.refresh.mockResolvedValue(true);
			deps.fetch.mockResolvedValue(mockResponse(401));

			const results = await Promise.all(
				Array.from({ length: 4 }, () => authFetch(new Request('https://api.example.com/api/x')))
			);

			expect(results.map((r) => r.status)).toEqual([401, 401, 401, 401]);
			expect(deps.fetch).toHaveBeenCalledTimes(8); // 4 × (initial + one retry); no extra rounds
		});
	});

	describe('401 on /api/auth/* endpoints', () => {
		test('does not trigger a refresh on auth endpoints', async ({ deps, authFetch }) => {
			deps.getValidToken.mockResolvedValue('token');
			deps.fetch.mockResolvedValue(mockResponse(401));

			const result = await authFetch(new Request('https://api.example.com/api/auth/login'));

			expect(result.status).toBe(401);
			expect(deps.refresh).not.toHaveBeenCalled();
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});
	});

	describe('body-bearing requests', () => {
		test('replays a POST with JSON body after refresh', async ({ deps, authFetch }) => {
			deps.getValidToken.mockResolvedValueOnce('stale').mockResolvedValueOnce('fresh');
			deps.fetch.mockResolvedValueOnce(mockResponse(401)).mockResolvedValueOnce(mockResponse(201, { ok: true }));
			deps.refresh.mockResolvedValue(true);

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

	describe('transient retry (idempotent requests only)', () => {
		test('retries a GET on 503 and returns the eventual 200', async ({ deps, authFetch }) => {
			deps.fetch.mockResolvedValueOnce(mockResponse(503)).mockResolvedValueOnce(mockResponse(200, { ok: true }));

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(200);
			expect(deps.fetch).toHaveBeenCalledTimes(2);
		});

		test('retries on 502 and 504 as well', async ({ deps, authFetch }) => {
			deps.fetch
				.mockResolvedValueOnce(mockResponse(502))
				.mockResolvedValueOnce(mockResponse(504))
				.mockResolvedValueOnce(mockResponse(200));

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(200);
			expect(deps.fetch).toHaveBeenCalledTimes(3);
		});

		test('gives up after the default max retries and returns the last response', async ({ deps, authFetch }) => {
			deps.fetch.mockResolvedValue(mockResponse(503));

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(503);
			expect(deps.fetch).toHaveBeenCalledTimes(4); // 1 initial + 3 retries
		});

		test('retries a GET on a network error, then succeeds', async ({ deps, authFetch }) => {
			deps.fetch.mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValueOnce(mockResponse(200));

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(200);
			expect(deps.fetch).toHaveBeenCalledTimes(2);
		});

		test('rethrows a network error once retries are exhausted', async ({ deps, authFetch }) => {
			deps.fetch.mockRejectedValue(new TypeError('Failed to fetch'));

			await expect(authFetch(new Request('https://api.example.com/api/users/me'))).rejects.toThrow('Failed to fetch');
			expect(deps.fetch).toHaveBeenCalledTimes(4);
		});

		test('does not retry a non-transient status (500)', async ({ deps, authFetch }) => {
			deps.fetch.mockResolvedValue(mockResponse(500));

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(500);
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		test('does not retry a POST on 503 (non-idempotent — avoids double mutation)', async ({ deps, authFetch }) => {
			deps.fetch.mockResolvedValue(mockResponse(503));

			const result = await authFetch(
				new Request('https://api.example.com/api/campaigns', {
					method: 'POST',
					headers: { 'Content-Type': 'application/json' },
					body: '{}'
				})
			);

			expect(result.status).toBe(503);
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		test('does not retry a POST on a network error (non-idempotent)', async ({ deps, authFetch }) => {
			deps.fetch.mockRejectedValue(new TypeError('Failed to fetch'));

			await expect(
				authFetch(
					new Request('https://api.example.com/api/campaigns', {
						method: 'POST',
						headers: { 'Content-Type': 'application/json' },
						body: '{}'
					})
				)
			).rejects.toThrow('Failed to fetch');
			expect(deps.fetch).toHaveBeenCalledTimes(1);
		});

		test('honours a custom maxRetries', async ({ deps }) => {
			deps.fetch.mockResolvedValue(mockResponse(503));
			const authFetch = createAuthFetch({ ...deps, maxRetries: 1, retryBaseMs: 0 });

			const result = await authFetch(new Request('https://api.example.com/api/users/me'));

			expect(result.status).toBe(503);
			expect(deps.fetch).toHaveBeenCalledTimes(2); // 1 initial + 1 retry
		});

		test('composes with refresh: transient 503 retry, then 401 triggers refresh, then succeeds', async ({
			deps,
			authFetch
		}) => {
			deps.getValidToken.mockResolvedValueOnce('stale').mockResolvedValue('fresh');
			deps.fetch
				.mockResolvedValueOnce(mockResponse(503)) // transient → retried with same token
				.mockResolvedValueOnce(mockResponse(401)) // now 401 → triggers refresh
				.mockResolvedValueOnce(mockResponse(200, { ok: true })); // post-refresh attempt
			deps.refresh.mockResolvedValue(true);

			const result = await authFetch(new Request('https://api.example.com/api/campaigns'));

			expect(result.status).toBe(200);
			expect(deps.refresh).toHaveBeenCalledTimes(1);
			expect(deps.fetch).toHaveBeenCalledTimes(3);
		});
	});

	describe('backoffMs (exponential + full jitter)', () => {
		test('is 0 when the base is 0', () => {
			expect(backoffMs(0, 0)).toBe(0);
			expect(backoffMs(5, 0)).toBe(0);
		});

		test('stays within [0, base * 2^attempt] across the jitter range', () => {
			const base = 300;
			for (let attempt = 0; attempt <= 4; attempt++) {
				const ceiling = base * 2 ** attempt;
				for (let i = 0; i < 50; i++) {
					const ms = backoffMs(attempt, base);
					expect(ms).toBeGreaterThanOrEqual(0);
					expect(ms).toBeLessThanOrEqual(ceiling);
				}
			}
		});

		test('grows exponentially at the jitter ceiling (random → 1)', () => {
			vi.spyOn(Math, 'random').mockReturnValue(1);
			expect(backoffMs(0, 300)).toBe(300);
			expect(backoffMs(1, 300)).toBe(600);
			expect(backoffMs(2, 300)).toBe(1200);
			expect(backoffMs(3, 300)).toBe(2400);
		});
	});
});
