import type { HandleClientError } from '@sveltejs/kit';
import { goto } from '$app/navigation';
import { SessionExpiredError } from '$lib/api/client';
import * as m from '$lib/i18n/messages-shared';
import { auth } from '$lib/stores/auth.svelte';

export const handleError: HandleClientError = ({ error }) => {
	if (error instanceof SessionExpiredError) {
		auth.expire();
		goto('/login?expired=1');
		return { message: m.auth_sessionexpired() };
	}
	return { message: m.errors_unexpectederror() };
};
