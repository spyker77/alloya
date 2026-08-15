import { browser } from '$app/environment';
import { getWorkspaceTrial } from '$lib/api/generated';
import type { TrialSummaryResponse } from '$lib/api/generated';

interface TrialState {
	summary: TrialSummaryResponse | null;
	isLoading: boolean;
	lastFetchedAt: Date | null;
	error: string | null;
	hasSettled: boolean;
}

// Reactive bag, same pattern as ``auth.svelte.ts``.
const state = $state<TrialState>({
	summary: null,
	isLoading: false,
	lastFetchedAt: null,
	error: null,
	hasSettled: false
});

const REFRESH_MS = 5 * 60 * 1000;
let refreshTimer: ReturnType<typeof setInterval> | null = null;

const TRIAL_FETCH_TIMEOUT_MS = 15_000;

async function refresh(): Promise<void> {
	if (!browser) return;
	state.isLoading = true;
	try {
		const data = await Promise.race([
			getWorkspaceTrial({ throwOnError: true }),
			new Promise<never>((_, reject) =>
				setTimeout(() => reject(new Error('trial request timed out')), TRIAL_FETCH_TIMEOUT_MS)
			)
		]);
		state.summary = data ?? null;
		state.lastFetchedAt = new Date();
		state.error = null;
	} catch (err) {
		// Non-fatal; banner just stays hidden/stale, no toast.
		state.error = err instanceof Error ? err.message : 'unknown';
	} finally {
		state.isLoading = false;
		state.hasSettled = true;
	}
}

function start(): void {
	if (!browser || refreshTimer !== null) return;
	void refresh();
	refreshTimer = setInterval(() => void refresh(), REFRESH_MS);
}

function stop(): void {
	if (refreshTimer !== null) {
		clearInterval(refreshTimer);
		refreshTimer = null;
	}
	state.summary = null;
	state.lastFetchedAt = null;
	state.error = null;
	state.hasSettled = false;
}

export const trial = {
	get state() {
		return state;
	},
	refresh,
	start,
	stop
};
