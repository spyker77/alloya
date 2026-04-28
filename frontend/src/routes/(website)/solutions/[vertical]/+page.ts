import { error } from '@sveltejs/kit';
import { getVerticalBySlug } from '$lib/data/industry-verticals';
import * as m from '$lib/i18n/messages';
import type { PageLoad } from './$types';

export const load: PageLoad = ({ params }) => {
	const vertical = getVerticalBySlug(params.vertical);

	if (!vertical) {
		error(404, { message: m.errors_verticalnotfound() });
	}

	return { vertical };
};
