import {
	getAnalyticsSummary,
	getCallsAnalytics,
	listAssistants,
	listCalls,
	listPhoneNumbers
} from '#lib/api/generated/index.js';
import { PERIOD_DAYS, PERIOD_GRANULARITY, type DashboardPeriod } from '#lib/constants.js';
import { todayLocalISO } from '#lib/utils/index.js';
import { collectPaged } from '#lib/utils/paginate.js';

import type { PageLoad } from './$types';

const DEFAULT_PERIOD: DashboardPeriod = 'month';

export const load: PageLoad = async () => {
	const startISO = todayLocalISO(PERIOD_DAYS[DEFAULT_PERIOD]);
	const endISO = todayLocalISO();

	const [summary, callsData, assistantsRes, phoneNumbers, recentRes] = await Promise.all([
		getAnalyticsSummary({
			query: { start_date: startISO, end_date: endISO },
			throwOnError: true
		}),
		getCallsAnalytics({
			query: { start_date: startISO, end_date: endISO, granularity: PERIOD_GRANULARITY[DEFAULT_PERIOD] },
			throwOnError: true
		}),
		listAssistants({ query: { page: 1, page_size: 1 }, throwOnError: true }),
		collectPaged((p, ps) => listPhoneNumbers({ query: { page: p, page_size: ps }, throwOnError: true })),
		listCalls({ query: { page: 1, page_size: 5 }, throwOnError: true })
	]);

	return {
		initialPeriod: DEFAULT_PERIOD,
		summary,
		callsData,
		totalAssistants: assistantsRes.total,
		phoneNumbers,
		recentCalls: recentRes.items
	};
};
