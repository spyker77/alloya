import { listAssistants, listCampaigns } from '$lib/api/generated';
import type { CampaignStatusEnum } from '$lib/api/generated';
import { collectPaged } from '$lib/utils/paginate';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ url }) => {
	const page = Number(url.searchParams.get('page') ?? 1);
	const page_size = Number(url.searchParams.get('page_size') ?? 20);
	const search = url.searchParams.get('search') || undefined;
	const status = (url.searchParams.get('status') as CampaignStatusEnum | null) || undefined;

	const [campaignsRes, assistants] = await Promise.all([
		listCampaigns({ query: { page, page_size, search, status }, throwOnError: true }),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
	]);

	return {
		campaigns: campaignsRes.items,
		totalCampaigns: campaignsRes.total,
		currentPage: campaignsRes.page,
		assistants
	};
};
