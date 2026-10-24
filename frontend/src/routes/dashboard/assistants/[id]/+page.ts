import { getAssistant, listRoles } from '#lib/api/generated/index.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async ({ params }) => {
	const [assistant, rolesResponse] = await Promise.all([
		getAssistant({ path: { assistant_id: params.id }, throwOnError: true }),
		listRoles({ throwOnError: true })
	]);

	return {
		assistant,
		roles: rolesResponse.roles
	};
};
