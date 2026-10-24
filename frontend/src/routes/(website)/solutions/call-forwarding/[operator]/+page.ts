import { error } from '@sveltejs/kit';
import { FORWARDING_OPERATORS, getOperatorBySlug } from '#lib/data/forwarding-operators.js';
import type { EntryGenerator, PageLoad } from './$types';

export const entries: EntryGenerator = () => FORWARDING_OPERATORS.map((operator) => ({ operator: operator.slug }));

export const load: PageLoad = ({ params }) => {
	const operator = getOperatorBySlug(params.operator);

	if (!operator) {
		error(404);
	}

	return { operator };
};
