import { error } from '@sveltejs/kit';
import { ASSISTANT_ROLES, getRoleBySlug } from '#lib/data/assistant-roles.js';
import * as m from '#lib/i18n/messages-shared.js';
import type { EntryGenerator, PageLoad } from './$types';

export const entries: EntryGenerator = () => ASSISTANT_ROLES.map((r) => ({ role: r.slug }));

export const load: PageLoad = ({ params }) => {
	const role = getRoleBySlug(params.role);

	if (!role) {
		error(404, m.errors_assistantnotfound());
	}

	return { role };
};
