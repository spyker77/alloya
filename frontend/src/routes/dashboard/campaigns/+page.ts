import { listAssistants, listCampaigns } from '$lib/api/generated';
import { collectPaged } from '$lib/utils/paginate';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [campaignsRes, assistants] = await Promise.all([
		listCampaigns({ throwOnError: true }),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
	]);

	return {
		campaigns: campaignsRes.items,
		assistants
	};
};
