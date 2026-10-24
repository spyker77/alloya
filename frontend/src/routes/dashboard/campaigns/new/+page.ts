import { listAssistants } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const assistants = await collectPaged((p, ps) =>
		listAssistants({ query: { page: p, page_size: ps }, throwOnError: true })
	);
	return { assistants };
};
