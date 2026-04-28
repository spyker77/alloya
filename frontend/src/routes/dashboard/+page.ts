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
		phoneNumbers: phonesRes.items,
		recentCalls: recentRes.items
	};
};
