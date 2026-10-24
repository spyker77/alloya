import { getCampaign, getCampaignStats, listAssistants, listCampaignCalls } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params }) => {
	const [campaign, stats, assistants, callsRes] = await Promise.all([
		getCampaign({ path: { campaign_id: params.id }, throwOnError: true }),
		getCampaignStats({ path: { campaign_id: params.id }, throwOnError: true }),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })),
		listCampaignCalls({ path: { campaign_id: params.id }, throwOnError: true })
	]);

	return { campaign, stats, assistants, calls: callsRes.items, totalCalls: callsRes.total };
};
