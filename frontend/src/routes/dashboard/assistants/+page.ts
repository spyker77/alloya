import { getAssistantLeaderboard, getAssistantsAnalytics, listAssistants } from '#lib/api/generated/index.js';
import { DEFAULT_PAGE_SIZE } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? DEFAULT_PAGE_SIZE);
	const search = url.searchParams.get('search') || undefined;
	const voice = url.searchParams.get('voice') || undefined;

	const [assistantsRes, leaderboard, assistantsAnalytics] = await Promise.all([
		listAssistants({ query: { page, page_size, search, voice }, throwOnError: true }),
		getAssistantLeaderboard({ query: { days: 30 }, throwOnError: true }),
		getAssistantsAnalytics({ throwOnError: true })
	]);

	return {
		assistants: assistantsRes.items,
		totalAssistants: assistantsRes.total,
		pageSize: assistantsRes.page_size,
		currentPage: assistantsRes.page,
		search: search ?? '',
		voice,
		leaderboard,
		assistantsAnalytics
	};
};
