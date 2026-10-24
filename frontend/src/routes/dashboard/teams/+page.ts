import { listTeams } from '#lib/api/generated/index.js';
import { DEFAULT_PAGE_SIZE } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? DEFAULT_PAGE_SIZE);
	const search = url.searchParams.get('search') || undefined;

	const res = await listTeams({ query: { page, page_size, search }, throwOnError: true });

	return {
		teams: res.items,
		total: res.total,
		currentPage: res.page,
		pageSize: res.page_size,
		search: search ?? ''
	};
};
