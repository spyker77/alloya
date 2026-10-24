import { redirect } from '@sveltejs/kit';
import { getCurrentWorkspace } from '#lib/api/generated/index.js';
import type { PageLoad } from './$types';

const MOVED_TABS: Record<string, string> = {
	phoneNumbers: '/dashboard/numbers',
	mcpServers: '/dashboard/integrations'
};

export const load: PageLoad = async ({ url }) => {
	const moved = MOVED_TABS[url.searchParams.get('tab') ?? ''];
	if (moved) redirect(307, moved);

	const workspace = await getCurrentWorkspace({ throwOnError: true });
	return { workspace };
};
