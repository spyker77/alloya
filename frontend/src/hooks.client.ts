import type { HandleClientError } from '@sveltejs/kit/hooks';
import { goto } from '$app/navigation';
import { SessionExpiredError } from '#lib/api/client.js';
import * as m from '#lib/i18n/messages-shared.js';
import { auth } from '#lib/stores/auth.svelte.js';
import { authRedirect } from '#lib/utils/auth-navigation.js';

export const handleError: HandleClientError = ({ kind, error, event }) => {
	if (kind !== 'unknown') return error;
	if (error instanceof SessionExpiredError) {
		auth.expire();
		void goto(authRedirect('expired', event.url)!, { replace: true });
		return { message: m.auth_sessionexpired() };
	}
	return { message: m.errors_unexpectederror() };
};
