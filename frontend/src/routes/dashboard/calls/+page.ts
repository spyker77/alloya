import { listCalls } from '#lib/api/generated/index.js';
import type { CallDirectionEnum, CallListResponse, CallStatusEnum, SentimentEnum } from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-shared.js';
import { getErrorMessage } from '#lib/utils/index.js';
import { DEFAULT_PAGE_SIZE } from '#lib/utils/paginate.js';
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

	let callsResponse: CallListResponse | undefined;
	let callsError = '';
	try {
		callsResponse = await listCalls({
			query: { page, page_size, search, status, direction, sentiment, assistant_id },
			throwOnError: true
		});
	} catch (err) {
		callsError = getErrorMessage(err, m.errors_failedtoloadcalls());
	}

	return {
		calls: callsResponse?.items ?? [],
		totalCalls: callsResponse?.total ?? 0,
		currentPage: callsResponse?.page ?? page,
		pageSize: callsResponse?.page_size ?? page_size,
		callsError,
		filters: { search, status, direction, sentiment, assistant_id }
	};
}) satisfies PageLoad;
