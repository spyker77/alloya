/**
 * Shared trial summary read by the dashboard banner. Refreshes every 5
 * minutes; checkout callbacks invalidate via ``trial.refresh()``.
 */

import { browser } from '$app/environment';
import { getWorkspaceTrial } from '$lib/api/generated';
import type { TrialSummaryResponse } from '$lib/api/generated';

interface TrialState {
	summary: TrialSummaryResponse | null;
	/** True between a ``refresh()`` call and the network reply. */
	isLoading: boolean;
	/** When the last non-failed refresh happened — ``null`` before first load. */
	lastFetchedAt: Date | null;
	error: string | null;
}

// Reactive bag, same pattern as ``auth.svelte.ts``.
const state = $state<TrialState>({
	summary: null,
	isLoading: false,
	lastFetchedAt: null,
	error: null
});

const REFRESH_MS = 5 * 60 * 1000;
let refreshTimer: ReturnType<typeof setInterval> | null = null;

async function refresh(): Promise<void> {
	if (!browser) return;
	state.isLoading = true;
	state.error = null;
	try {
		const data = await getWorkspaceTrial({ throwOnError: true });
		state.summary = data ?? null;
		state.lastFetchedAt = new Date();
	} catch (err) {
		// Non-fatal; banner just stays hidden/stale, no toast.
		state.error = err instanceof Error ? err.message : 'unknown';
	} finally {
		state.isLoading = false;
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
}

export const trial = {
	get state() {
		return state;
	},
	refresh,
	start,
	stop
};
