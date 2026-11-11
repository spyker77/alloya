import { listAssistants, listPhoneNumbers } from '#lib/api/generated/index.js';
import { collectPaged } from '#lib/utils/paginate.js';

import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [phoneNumbers, assistants] = await Promise.all([
		collectPaged((p, ps) => listPhoneNumbers({ query: { page: p, page_size: ps }, throwOnError: true })),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
	]);

	return { phoneNumbers, assistants };
};
