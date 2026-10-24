import { getAnalyticsSummary, listAssistants } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';
import type { LayoutLoad } from './$types';

export const load = (async ({ route, depends }) => {
	if (route.id !== '/dashboard/calls') return { assistants: [], summary: null };
	depends('alloya:calls-metadata');
	const [assistants, summary] = await Promise.all([
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })),
		getAnalyticsSummary({ throwOnError: true })
	]);
	return { assistants, summary };
}) satisfies LayoutLoad;
