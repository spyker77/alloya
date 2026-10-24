import { listAssistants, listTeamTemplates } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [assistants, templates] = await Promise.all([
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })),
		listTeamTemplates({ throwOnError: true })
	]);
	return { assistants, templates: templates.templates };
};
