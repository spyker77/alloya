import type { HandleClientError } from '@sveltejs/kit';
import { goto } from '$app/navigation';
import { SessionExpiredError } from '$lib/api/client';
import * as m from '$lib/i18n/messages-shared';
import { auth } from '$lib/stores/auth.svelte';
import { authRedirect } from '$lib/utils/auth-navigation';

export const handleError: HandleClientError = ({ error, event }) => {
	if (error instanceof SessionExpiredError) {
		auth.expire();
		goto(authRedirect('expired', event.url)!, { replaceState: true });
		return { message: m.auth_sessionexpired() };
	}
	return { message: m.errors_unexpectederror() };
};
