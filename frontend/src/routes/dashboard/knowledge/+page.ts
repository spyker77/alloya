import { listDocuments } from '#lib/api/generated/index.js';
import { DEFAULT_PAGE_SIZE } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? DEFAULT_PAGE_SIZE);

	const docsResponse = await listDocuments({ query: { page, page_size }, throwOnError: true });

	return {
		documents: docsResponse.items,
		total: docsResponse.total,
		pageSize: docsResponse.page_size,
		currentPage: docsResponse.page
	};
};
