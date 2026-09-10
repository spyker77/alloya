import { listCalls } from '$lib/api/generated';
import type { CallDirectionEnum, CallStatusEnum, SentimentEnum } from '$lib/api/generated';
import { DEFAULT_PAGE_SIZE } from '$lib/utils/paginate';
import type { PageLoad } from './$types';

export const load = (async ({ url, depends }) => {
	depends('alloya:calls');
	const requestedPage = Number(url.searchParams.get('page') ?? 1);
	const requestedSize = Number(url.searchParams.get('page_size') ?? DEFAULT_PAGE_SIZE);
	const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;
	const page_size =
		Number.isSafeInteger(requestedSize) && requestedSize > 0 && requestedSize <= 100
			? requestedSize
			: DEFAULT_PAGE_SIZE;
	const search = url.searchParams.get('search') || undefined;
	const status = (url.searchParams.get('status') as CallStatusEnum | null) || undefined;
	const direction = (url.searchParams.get('direction') as CallDirectionEnum | null) || undefined;
	const sentiment = (url.searchParams.get('sentiment') as SentimentEnum | null) || undefined;
	const assistant_id = url.searchParams.get('assistant_id') || undefined;

	const callsResponse = await listCalls({
		query: { page, page_size, search, status, direction, sentiment, assistant_id },
		throwOnError: true
	});

	return {
		calls: callsResponse.items,
		totalCalls: callsResponse.total,
		currentPage: callsResponse.page,
		pageSize: callsResponse.page_size,
		filters: { search, status, direction, sentiment }
	};
}) satisfies PageLoad;
