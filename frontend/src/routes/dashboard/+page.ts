import {
	getAnalyticsSummary,
	getCallsAnalytics,
	listAssistants,
	listCalls,
	listPhoneNumbers
} from '$lib/api/generated';
import { PERIOD_DAYS, PERIOD_GRANULARITY, type DashboardPeriod } from '$lib/constants';
import { todayLocalISO } from '$lib/utils';
import type { PageLoad } from './$types';

const DEFAULT_PERIOD: DashboardPeriod = 'month';

export const load: PageLoad = async () => {
	const startISO = todayLocalISO(PERIOD_DAYS[DEFAULT_PERIOD]);
	const endISO = todayLocalISO();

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
