import {
	getAnalyticsSummary,
	getCallsAnalytics,
	listAssistants,
	listCalls,
	listPhoneNumbers
} from '$lib/api/generated';
import { PERIOD_DAYS, PERIOD_GRANULARITY, type DashboardPeriod } from '$lib/constants';
import type { PageLoad } from './$types';

const DEFAULT_PERIOD: DashboardPeriod = 'month';

export const load: PageLoad = async () => {
	// First paint uses the default period (month). The page-level period
	// selector re-fetches summary + chart data on change without a route
	// reload — see ``+page.svelte``.
	const endDate = new Date();
	const startDate = new Date(Date.now() - PERIOD_DAYS[DEFAULT_PERIOD] * 24 * 60 * 60 * 1000);
	const startISO = startDate.toISOString().slice(0, 10);
	const endISO = endDate.toISOString().slice(0, 10);

	const [summary, callsData, assistantsRes, phonesRes, recentRes] = await Promise.all([
		getAnalyticsSummary({
			query: { start_date: startISO, end_date: endISO },
			throwOnError: true
		}),
		getCallsAnalytics({
			query: { start_date: startISO, end_date: endISO, granularity: PERIOD_GRANULARITY[DEFAULT_PERIOD] },
			throwOnError: true
		}),
		listAssistants({ query: { page: 1, page_size: 1 }, throwOnError: true }),
		listPhoneNumbers({ throwOnError: true }),
		listCalls({ query: { page: 1, page_size: 5 }, throwOnError: true })
	]);

	return {
		initialPeriod: DEFAULT_PERIOD,
		summary,
		callsData,
		totalAssistants: assistantsRes.total,
		// Pass the full list so the page can keep both "active" and "suspended"
		// counters live via WebSocket without re-fetching. Lists are bounded by
		// rental tiers, so size is fine to ship to the client.
		phoneNumbers: phonesRes.items,
		recentCalls: recentRes.items
	};
};
