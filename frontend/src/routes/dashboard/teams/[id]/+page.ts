import { getTeam, listAssistants } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params }) => {
	const [team, assistantsRes] = await Promise.all([
		getTeam({ path: { team_id: params.id }, throwOnError: true }),
		listAssistants({ query: { page: 1, page_size: 100 }, throwOnError: true })
	]);

	return {
		team,
		assistants: assistantsRes.items
	};
};
