import { error } from '@sveltejs/kit';
import { getRoleBySlug } from '$lib/data/assistant-roles';
import * as m from '$lib/i18n/messages';
import type { PageLoad } from './$types';

export const load: PageLoad = ({ params }) => {
	const role = getRoleBySlug(params.role);

	if (!role) {
		error(404, { message: m.errors_assistantnotfound() });
	}

	return { role };
};
