import { getCurrentWorkspace } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const workspace = await getCurrentWorkspace({ throwOnError: true });
	return { workspace };
};
