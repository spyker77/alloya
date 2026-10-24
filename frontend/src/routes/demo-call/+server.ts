import { BACKEND_URL, INTERNAL_API_KEY } from '$app/env/private';
import * as m from '#lib/i18n/messages-shared.js';
import type { RequestHandler } from './$types';

const E164_REGEX = /^\+[1-9]\d{6,14}$/;

export const POST: RequestHandler = async ({ request }) => {
	let body: {
		phone_number?: string;
		context?: string;
		locale?: string;
		fax_number?: string;
		rendered_at_ms?: number;
	};
	try {
		body = await request.json();
	} catch {
		return Response.json({ error: m.errors_invalidrequest() }, { status: 400 });
	}

	const phone = body.phone_number?.trim();
	if (!phone || !E164_REGEX.test(phone)) {
		return Response.json({ error: m.errors_invalidphone() }, { status: 400 });
	}

	const backendUrl = BACKEND_URL || 'http://backend:8000';
	const internalKey = INTERNAL_API_KEY || '';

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
				...(body.locale && { locale: body.locale }),
				...(body.fax_number !== undefined && { fax_number: body.fax_number }),
				...(body.rendered_at_ms !== undefined && { rendered_at_ms: body.rendered_at_ms })
			})
		});

		const data = await response.json();

		if (!response.ok) {
			const message = data?.error?.message || data?.detail || m.errors_initiatedemocall();
			return Response.json({ error: message }, { status: response.status });
		}

		return Response.json(data);
	} catch (err) {
		console.error('Demo call proxy error:', err);
		return Response.json({ error: m.errors_serviceunavailable() }, { status: 503 });
	}
};
