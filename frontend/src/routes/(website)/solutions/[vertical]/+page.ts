import { error } from '@sveltejs/kit';
import { INDUSTRY_VERTICALS, getVerticalBySlug } from '#lib/data/industry-verticals.js';
import * as m from '#lib/i18n/messages-shared.js';
import type { EntryGenerator, PageLoad } from './$types';

export const entries: EntryGenerator = () => INDUSTRY_VERTICALS.map((v) => ({ vertical: v.slug }));

export const load: PageLoad = ({ params }) => {
	const vertical = getVerticalBySlug(params.vertical);

	if (!vertical) {
		error(404, m.errors_verticalnotfound());
	}

	return { vertical };
};
