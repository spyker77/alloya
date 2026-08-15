import { listAssistants, listPhoneNumbers } from '$lib/api/generated';
import { collectPaged } from '$lib/utils/paginate';

import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [phoneResponse, assistants] = await Promise.all([
		listPhoneNumbers({ throwOnError: true }),
		collectPaged((p, ps) => listAssistants({ query: { page: p, page_size: ps }, throwOnError: true }))
	]);

	return { phoneNumbers: phoneResponse.items, assistants };
};
