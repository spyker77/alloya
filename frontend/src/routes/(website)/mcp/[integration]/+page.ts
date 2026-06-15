import { error } from '@sveltejs/kit';
import { MCP_INTEGRATIONS, getIntegrationBySlug } from '$lib/data/mcp-integrations';
import * as m from '$lib/i18n/messages-shared';
import type { EntryGenerator, PageLoad } from './$types';

export const entries: EntryGenerator = () => MCP_INTEGRATIONS.map((i) => ({ integration: i.slug }));

export const load: PageLoad = ({ params }) => {
	const integration = getIntegrationBySlug(params.integration);

	if (!integration) {
		error(404, { message: m.errors_pagenotfound() });
	}

	return { integration };
};
