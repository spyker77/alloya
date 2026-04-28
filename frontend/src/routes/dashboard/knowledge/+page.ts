import { listDocuments, listSources } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const tab = url.searchParams.get('tab');

	// Always load documents (they're the default tab) — only uploaded files.
	const docsPromise = listDocuments({
		query: { page: 1, page_size: 50, source_type: 'upload' },
		throwOnError: true
	});

	// Pre-load website sources if that tab is active (paginated).
	const websitePage = Number(url.searchParams.get('websites_page')) || 1;
	const websitePageSize = Number(url.searchParams.get('websites_page_size')) || 20;
	const websitesPromise =
		tab === 'websites'
			? listSources({ query: { page: websitePage, page_size: websitePageSize }, throwOnError: true })
			: null;

	const [docsResponse, websitesResponse] = await Promise.all([docsPromise, websitesPromise]);

	return {
		documents: docsResponse.items,
		websiteSources: websitesResponse?.items ?? null,
		websitesTotal: websitesResponse?.total ?? 0,
		websitesPage: websitesResponse?.page ?? 1,
		websitesPageSize: websitePageSize
	};
};
