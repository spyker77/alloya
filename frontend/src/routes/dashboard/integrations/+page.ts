import { listConnections, listMcpConnections, listProviders } from '#lib/api/generated/index.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [providers, connections, mcpConnections] = await Promise.all([
		listProviders({ throwOnError: true }),
		listConnections({ throwOnError: true }),
		listMcpConnections({ throwOnError: true })
	]);
	return {
		providers: providers.items,
		connections: connections.items,
		mcpConnections: mcpConnections.items
	};
};
