import { getAssistantLeaderboard, getAssistantsAnalytics, listAssistants } from '$lib/api/generated';
import type { LanguageEnum } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? 20);
	const search = url.searchParams.get('search') || undefined;
	const voice = url.searchParams.get('voice') || undefined;
	// URL query params arrive as raw strings; the backend validates against
	// ``LanguageEnum`` either way, so the cast only narrows for TS.
	const language = (url.searchParams.get('language') as LanguageEnum | null) || undefined;

	const [assistantsRes, leaderboard, assistantsAnalytics] = await Promise.all([
		listAssistants({ query: { page, page_size, search, voice, language }, throwOnError: true }),
		getAssistantLeaderboard({ query: { days: 0 }, throwOnError: true }),
		getAssistantsAnalytics({ throwOnError: true })
	]);

	return {
		assistants: assistantsRes.items,
		totalAssistants: assistantsRes.total,
		currentPage: assistantsRes.page,
		leaderboard,
		assistantsAnalytics
	};
};
