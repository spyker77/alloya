import { redirect } from '@sveltejs/kit';

import type { RequestHandler } from './$types';

export const GET: RequestHandler = ({ url }) => {
	const params = new URLSearchParams(url.searchParams);
	const code = params.get('code');
	params.delete('code');
	if (code) params.set('ref', code);
	const query = params.toString();
	redirect(307, `/register${query ? `?${query}` : ''}`);
};
