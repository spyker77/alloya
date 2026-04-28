import { getSource, listPages } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params }) => {
	const [source, pagesRes] = await Promise.all([
		getSource({ path: { source_id: params.id }, throwOnError: true }),
		listPages({ path: { source_id: params.id }, throwOnError: true })
	]);

	return { source, pages: pagesRes.items };
};
