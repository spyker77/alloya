import { describe, it, expect, vi, afterEach } from 'vitest';

describe('tryRefresh retry policy', () => {
	afterEach(() => {
		vi.useRealTimers();
		vi.unstubAllGlobals();
		vi.resetModules();
	});

	const refreshResponse = (status: number, body: unknown = {}) =>
		new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

	it('retries on a network error, then succeeds', async () => {
		const fetchMock = vi
			.fn()
			.mockRejectedValueOnce(new TypeError('Failed to fetch'))
			.mockResolvedValueOnce(refreshResponse(200, { access_token: 'fresh' }));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('$lib/api/client');

		vi.useFakeTimers();
		const p = tryRefresh();
		await vi.runAllTimersAsync();

		await expect(p).resolves.toBe(true);
		expect(fetchMock).toHaveBeenCalledTimes(2);
	});

	it('does NOT retry on a 5xx response (cookie may have rotated server-side)', async () => {
		const fetchMock = vi.fn().mockResolvedValue(refreshResponse(503));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('$lib/api/client');

		await expect(tryRefresh()).resolves.toBe(false);
		expect(fetchMock).toHaveBeenCalledTimes(1);
	});

	it('does NOT retry on a 401 (genuinely invalid/expired refresh token)', async () => {
		const fetchMock = vi.fn().mockResolvedValue(refreshResponse(401));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('$lib/api/client');

		await expect(tryRefresh()).resolves.toBe(false);
		expect(fetchMock).toHaveBeenCalledTimes(1);
	});

	it('gives up after the max retries on a persistent network error', async () => {
		const fetchMock = vi.fn().mockRejectedValue(new TypeError('Failed to fetch'));
		vi.stubGlobal('fetch', fetchMock);
		const { tryRefresh } = await import('$lib/api/client');

		vi.useFakeTimers();
		const p = tryRefresh();
		await vi.runAllTimersAsync();

		await expect(p).resolves.toBe(false);
		expect(fetchMock).toHaveBeenCalledTimes(4); // 1 initial + 3 retries
	});
});
