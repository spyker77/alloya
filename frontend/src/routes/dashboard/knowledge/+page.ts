import { listDocuments } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? 20);

	const docsResponse = await listDocuments({ query: { page, page_size }, throwOnError: true });

	return {
		documents: docsResponse.items,
		total: docsResponse.total,
		currentPage: docsResponse.page
	};
};
