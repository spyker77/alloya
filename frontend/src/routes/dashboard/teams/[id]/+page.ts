import { getTeam, listAssistants } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params }) => {
	const [team, assistants] = await Promise.all([
		getTeam({ path: { team_id: params.id }, throwOnError: true }),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
	]);

	return {
		team,
		assistants
	};
};
