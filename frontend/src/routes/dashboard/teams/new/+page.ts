import { listAssistants, listTeamTemplates } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [assistants, templates] = await Promise.all([
		listAssistants({ query: { page: 1, page_size: 100 }, throwOnError: true }),
		listTeamTemplates({ throwOnError: true })
	]);
	return { assistants: assistants.items, templates: templates.templates };
};
