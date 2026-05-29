import { listDocuments } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const docsResponse = await listDocuments({
		query: { page: 1, page_size: 50 },
		throwOnError: true
	});

	return {
		documents: docsResponse.items
	};
};
