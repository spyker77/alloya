import { json } from '@sveltejs/kit';
import { env } from '$env/dynamic/private';
import * as m from '$lib/i18n/messages';
import type { RequestHandler } from './$types';

const E164_REGEX = /^\+[1-9]\d{6,14}$/;

/**
 * Server-side proxy for website demo calls.
 *
 * Browser → SvelteKit (+server.ts) → Backend /api/calls/demo
 *
 * The browser never talks to the backend directly for this flow.
 * SvelteKit's built-in CSRF protection rejects cross-origin POSTs,
 * and the backend endpoint requires an internal API key that only
 * this server knows.
 */
export const POST: RequestHandler = async ({ request }) => {
	let body: { phone_number?: string; context?: string; locale?: string };
	try {
		body = await request.json();
	} catch {
		return json({ error: m.errors_invalidrequest() }, { status: 400 });
	}

	const phone = body.phone_number?.trim();
	if (!phone || !E164_REGEX.test(phone)) {
		return json({ error: m.errors_invalidphone() }, { status: 400 });
	}

	// Backend is on the same Docker network — call it directly.
	const backendUrl = env.BACKEND_URL || 'http://backend:8000';
	const internalKey = env.INTERNAL_API_KEY || '';

	try {
		const response = await fetch(`${backendUrl}/api/calls/demo`, {
			method: 'POST',
			headers: {
				'Content-Type': 'application/json',
				'X-Internal-Key': internalKey
			},
			body: JSON.stringify({
				phone_number: phone,
				...(body.context && { context: body.context }),
				...(body.locale && { locale: body.locale })
			})
		});

		const data = await response.json();

		if (!response.ok) {
			const message = data?.error?.message || data?.detail || m.errors_initiatedemocall();
			return json({ error: message }, { status: response.status });
		}

		return json(data);
	} catch (err) {
		console.error('Demo call proxy error:', err);
		return json({ error: m.errors_serviceunavailable() }, { status: 503 });
	}
};
