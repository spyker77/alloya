import { getAnalyticsSummary, listAssistants, listCalls } from '$lib/api/generated';
import type { CallDirectionEnum, CallStatusEnum } from '$lib/api/generated';
import { DEFAULT_PAGE_SIZE, collectPaged } from '$lib/utils/paginate';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? DEFAULT_PAGE_SIZE);
	const search = url.searchParams.get('search') || undefined;
	const status = (url.searchParams.get('status') as CallStatusEnum | null) || undefined;
	const direction = (url.searchParams.get('direction') as CallDirectionEnum | null) || undefined;
	const assistant_id = url.searchParams.get('assistant_id') || undefined;

	const [callsResponse, assistants, summary] = await Promise.all([
		listCalls({
			query: { page, page_size, search, status, direction, assistant_id },
			throwOnError: true
		}),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })),
		getAnalyticsSummary({ throwOnError: true })
	]);

	return {
		calls: callsResponse.items,
		totalCalls: callsResponse.total,
		currentPage: callsResponse.page,
		assistants,
		summary
	};
};
