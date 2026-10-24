import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { createMockTrialSummary } from '../../setup';

const { mockGetWorkspaceTrial } = vi.hoisted(() => ({
	mockGetWorkspaceTrial: vi.fn()
}));

vi.mock('#lib/api/generated/index.js', () => ({
	getWorkspaceTrial: mockGetWorkspaceTrial
}));

beforeAll(async () => {
	await import('#lib/stores/trial.svelte.js');
});

describe('trial store', () => {
	let trial: Awaited<typeof import('#lib/stores/trial.svelte.js')>['trial'];

	beforeEach(async () => {
		vi.resetModules();
		vi.useFakeTimers();

		const module = await import('#lib/stores/trial.svelte.js');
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
			const payload = createMockTrialSummary();
			mockGetWorkspaceTrial.mockResolvedValue(payload);

			await trial.refresh();

			expect(trial.state.summary).toEqual(payload);
			expect(trial.state.error).toBe(null);
			expect(trial.state.lastFetchedAt).toBeInstanceOf(Date);
		});

		it('clears summary when the endpoint returns null (workspace no longer trialing)', async () => {
			mockGetWorkspaceTrial.mockResolvedValueOnce(createMockTrialSummary());
			await trial.refresh();
			expect(trial.state.summary).not.toBe(null);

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
			mockGetWorkspaceTrial.mockResolvedValue(createMockTrialSummary());
			trial.start();
			await vi.waitFor(() => {
				expect(trial.state.summary).not.toBe(null);
			});

			trial.stop();

			expect(trial.state.summary).toBe(null);
			expect(trial.state.lastFetchedAt).toBe(null);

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
			expect(mockGetWorkspaceTrial).toHaveBeenCalledTimes(2);
		});
	});
});
