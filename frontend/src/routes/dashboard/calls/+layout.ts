import { ApiValidationError } from '#lib/api/client.js';
import { getAnalyticsSummary, listAssistants } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';
import type { LayoutLoad } from './$types';

export const load = (async ({ route, url, depends }) => {
	if (route.id !== '/dashboard/calls') return { assistants: [], summary: null };
	depends('alloya:calls-metadata');
	const assistant_id = url.searchParams.get('assistant_id') || undefined;
	const [assistants, summary] = await Promise.all([
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })),
		getAnalyticsSummary({ query: { assistant_id }, throwOnError: true }).catch((error: unknown) => {
			if (error instanceof ApiValidationError && error.fieldErrors.assistant_id) return null;
			throw error;
		})
	]);
	return { assistants, summary };
}) satisfies LayoutLoad;
