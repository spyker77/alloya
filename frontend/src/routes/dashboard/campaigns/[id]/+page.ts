import { getCampaign, getCampaignStats, listAssistants, listCampaignCalls } from '$lib/api/generated';
import type { CallSummaryResponse } from '$lib/api/generated';
import { collectPaged } from '$lib/utils/paginate';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params }) => {
	const [campaign, stats, assistants] = await Promise.all([
		getCampaign({ path: { campaign_id: params.id }, throwOnError: true }),
		getCampaignStats({ path: { campaign_id: params.id }, throwOnError: true }),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
	]);

	// Campaign calls loaded separately — can fail gracefully for new campaigns.
	let calls: CallSummaryResponse[] = [];
	let totalCalls = 0;
	try {
		const callsRes = await listCampaignCalls({ path: { campaign_id: params.id }, throwOnError: true });
		calls = callsRes.items;
		totalCalls = callsRes.total;
	} catch {
		// Ignore: campaign calls endpoint returns 404 for new campaigns.
	}

	return { campaign, stats, assistants, calls, totalCalls };
};
