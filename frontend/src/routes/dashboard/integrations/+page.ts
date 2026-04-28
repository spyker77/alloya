import { listConnections, listProviders } from '$lib/api/generated';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const [providers, connections] = await Promise.all([
		listProviders({ throwOnError: true }),
		listConnections({ throwOnError: true })
	]);
	return {
		providers: providers.items,
		connections: connections.items
	};
};
