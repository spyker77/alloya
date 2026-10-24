import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

beforeAll(async () => {
	await import('#lib/api/client.js');
});

describe('session token refresh', () => {
	afterEach(() => {
		vi.useRealTimers();
		vi.unstubAllGlobals();
		vi.resetModules();
	});

	const refreshResponse = (status: number, body: unknown = {}) =>
		new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

	it('stores the token and returns true on success', async () => {
		vi.stubGlobal('fetch', vi.fn().mockResolvedValue(refreshResponse(200, { access_token: 'fresh' })));
		const { tryRefresh, getToken } = await import('#lib/api/client.js');

		await expect(tryRefresh()).resolves.toBe(true);
		expect(getToken()).toBe('fresh');
	});

	it('clears the token on a 401 (invalid/expired/revoked refresh) and does not retry', async () => {
		const fetchMock = vi.fn().mockResolvedValue(refreshResponse(401));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh, getToken, setToken } = await import('#lib/api/client.js');
		setToken('stale');

		await expect(tryRefresh()).resolves.toBe(false);
		expect(getToken()).toBeNull(); // session torn down — the genuine case
		expect(fetchMock).toHaveBeenCalledTimes(1);
	});

	it('retries a gateway 5xx, then succeeds', async () => {
		const fetchMock = vi
			.fn()
			.mockResolvedValueOnce(refreshResponse(503))
			.mockResolvedValueOnce(refreshResponse(502))
			.mockResolvedValueOnce(refreshResponse(200, { access_token: 'fresh' }));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('#lib/api/client.js');

		vi.useFakeTimers();
		const p = tryRefresh();
		await vi.runAllTimersAsync();

		await expect(p).resolves.toBe(true);
		expect(fetchMock).toHaveBeenCalledTimes(3);
	});

	it('does NOT clear the token when a gateway 5xx is exhausted (a server hiccup is not a logout)', async () => {
		const fetchMock = vi.fn().mockResolvedValue(refreshResponse(503));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh, getToken, setToken } = await import('#lib/api/client.js');
		setToken('keep-me');

		vi.useFakeTimers();
		const p = tryRefresh();
		await vi.runAllTimersAsync();

		await expect(p).resolves.toBe(false);
		expect(getToken()).toBe('keep-me');
		expect(fetchMock).toHaveBeenCalledTimes(4); // 1 initial + 3 retries
	});

	it('retries a network error, then succeeds', async () => {
		const fetchMock = vi
			.fn()
			.mockRejectedValueOnce(new TypeError('Failed to fetch'))
			.mockResolvedValueOnce(refreshResponse(200, { access_token: 'fresh' }));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('#lib/api/client.js');

		vi.useFakeTimers();
		const p = tryRefresh();
		await vi.runAllTimersAsync();

		await expect(p).resolves.toBe(true);
		expect(fetchMock).toHaveBeenCalledTimes(2);
	});

	it('keeps the token on a persistent network failure', async () => {
		const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh, getToken, setToken } = await import('#lib/api/client.js');
		setToken('keep-me');

		vi.useFakeTimers();
		const p = tryRefresh();
		await vi.runAllTimersAsync();

		await expect(p).resolves.toBe(false);
		expect(getToken()).toBe('keep-me'); // connectivity, not auth — never log out
		expect(fetchMock).toHaveBeenCalledTimes(4);
	});

	it('single-flight: concurrent callers share ONE network refresh', async () => {
		const fetchMock = vi.fn().mockResolvedValue(refreshResponse(200, { access_token: 'fresh' }));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('#lib/api/client.js');

		const results = await Promise.all([tryRefresh(), tryRefresh(), tryRefresh()]);

		expect(results).toEqual([true, true, true]);
		expect(fetchMock).toHaveBeenCalledTimes(1); // deduped — not three refreshes
	});

	describe('getValidToken (proactive)', () => {
		const jwt = (claims: Record<string, unknown>) => `h.${btoa(JSON.stringify(claims))}.s`;
		const future = () => Math.floor(Date.now() / 1000) + 3600;
		const past = () => Math.floor(Date.now() / 1000) - 3600;

		it('returns a non-expired token without refreshing', async () => {
			const fetchMock = vi.fn();
			vi.stubGlobal('fetch', fetchMock);
			const { getValidToken, setToken } = await import('#lib/api/client.js');
			const token = jwt({ exp: future() });
			setToken(token);

			await expect(getValidToken()).resolves.toBe(token);
			expect(fetchMock).not.toHaveBeenCalled();
		});

		it('returns null without refreshing when there is no token', async () => {
			const fetchMock = vi.fn();
			vi.stubGlobal('fetch', fetchMock);
			const { getValidToken, setToken } = await import('#lib/api/client.js');
			setToken(null);

			await expect(getValidToken()).resolves.toBeNull();
			expect(fetchMock).not.toHaveBeenCalled();
		});

		it('refreshes an expired token and returns the fresh one', async () => {
			const fetchMock = vi.fn().mockResolvedValue(refreshResponse(200, { access_token: 'fresh' }));
			vi.stubGlobal('fetch', fetchMock);
			const { getValidToken, setToken } = await import('#lib/api/client.js');
			setToken(jwt({ exp: past() }));

			await expect(getValidToken()).resolves.toBe('fresh');
			expect(fetchMock).toHaveBeenCalledTimes(1);
		});

		it('single-flight: concurrent expired reads share ONE refresh (no 401 storm)', async () => {
			const fetchMock = vi.fn().mockResolvedValue(refreshResponse(200, { access_token: 'fresh' }));
			vi.stubGlobal('fetch', fetchMock);
			const { getValidToken, setToken } = await import('#lib/api/client.js');
			setToken(jwt({ exp: past() }));

			const results = await Promise.all([getValidToken(), getValidToken(), getValidToken()]);

			expect(results).toEqual(['fresh', 'fresh', 'fresh']);
			expect(fetchMock).toHaveBeenCalledTimes(1);
		});
	});
});
