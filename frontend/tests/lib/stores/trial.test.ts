import { describe, it, expect, beforeEach, vi, afterEach } from 'vitest';

vi.mock('$app/environment', () => ({
	browser: true
}));

const mockGetWorkspaceTrial = vi.fn();
vi.mock('$lib/api/generated', () => ({
	getWorkspaceTrial: mockGetWorkspaceTrial
}));

describe('trial store', () => {
	let trial: Awaited<typeof import('$lib/stores/trial.svelte')>['trial'];

	beforeEach(async () => {
		vi.useFakeTimers();
		vi.resetModules();
		mockGetWorkspaceTrial.mockReset();

		const module = await import('$lib/stores/trial.svelte');
		trial = module.trial;
	});

	afterEach(() => {
		trial.stop();
		vi.useRealTimers();
	});

	describe('initial state', () => {
		it('starts with empty state', () => {
			expect(trial.state.summary).toBe(null);
			expect(trial.state.isLoading).toBe(false);
			expect(trial.state.lastFetchedAt).toBe(null);
			expect(trial.state.error).toBe(null);
		});
	});

	describe('refresh', () => {
		it('stores the summary returned by the endpoint', async () => {
			const payload = {
				plan_name: 'Trial',
				included_minutes: 50,
				used_minutes: 5,
				remaining_minutes: 45,
				at_cap: false
			};
			mockGetWorkspaceTrial.mockResolvedValue(payload);

			await trial.refresh();

			expect(trial.state.summary).toEqual(payload);
			expect(trial.state.error).toBe(null);
			expect(trial.state.lastFetchedAt).toBeInstanceOf(Date);
		});

		it('clears summary when the endpoint returns null (workspace no longer trialing)', async () => {
			mockGetWorkspaceTrial.mockResolvedValueOnce({
				plan_name: 'Trial',
				included_minutes: 50,
				used_minutes: 5,
				remaining_minutes: 45,
				at_cap: false
			});
			await trial.refresh();
			expect(trial.state.summary).not.toBe(null);

			// Simulate the user completing checkout — endpoint now returns null.
			mockGetWorkspaceTrial.mockResolvedValueOnce(null);
			await trial.refresh();
			expect(trial.state.summary).toBe(null);
		});

		it('records error on network failure without throwing', async () => {
			mockGetWorkspaceTrial.mockRejectedValue(new Error('network boom'));

			await expect(trial.refresh()).resolves.toBeUndefined();

			expect(trial.state.summary).toBe(null);
			expect(trial.state.error).toBe('network boom');
		});
	});

	describe('start / stop', () => {
		it('kicks off an initial fetch on start', async () => {
			mockGetWorkspaceTrial.mockResolvedValue(null);
			trial.start();

			await vi.waitFor(() => {
				expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(1);
			});
		});

		it('polls every 5 minutes while running', async () => {
			mockGetWorkspaceTrial.mockResolvedValue(null);
			trial.start();

			await vi.waitFor(() => {
				expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(1);
			});

			await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
			expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(2);

			await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
			expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(3);
		});

		it('stop cancels polling and clears state', async () => {
			mockGetWorkspaceTrial.mockResolvedValue({
				plan_name: 'Trial',
				included_minutes: 50,
				current_period_end: '2026-05-21T00:00:00Z',
				seconds_remaining: 86_400,
				expired: false
			});
			trial.start();
			await vi.waitFor(() => {
				expect(trial.state.summary).not.toBe(null);
			});

			trial.stop();

			expect(trial.state.summary).toBe(null);
			expect(trial.state.lastFetchedAt).toBe(null);

			// No further polls should fire after stop.
			const callsBefore = mockGetWorkspaceTrial.mock.calls.length;
			await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
			expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(callsBefore);
		});

		it('is idempotent — calling start twice does not spawn a second interval', async () => {
			mockGetWorkspaceTrial.mockResolvedValue(null);
			trial.start();
			trial.start();
			await vi.waitFor(() => {
				expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(1);
			});

			await vi.advanceTimersByTimeAsync(5 * 60 * 1000);
			// Still just one tick, not two.
			expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(2);
		});
	});
});
