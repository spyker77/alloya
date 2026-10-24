import { listRoles } from '#lib/api/generated/index.js';
import type { PageLoad } from './$types';

export const load: PageLoad = async () => {
	const rolesResponse = await listRoles({ throwOnError: true });

	return {
		roles: rolesResponse.roles
	};
};
