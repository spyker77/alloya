import type { page } from '$app/state';
import type { AuthStatus } from '#lib/stores/auth.svelte.js';

export const MAX_RETURN_DESTINATION_LENGTH = 2048;

export function validateDashboardDestination(value: string | null): string | null {
	if (!value || value.length > MAX_RETURN_DESTINATION_LENGTH) return null;
	if (/[\p{Cc}\\]/u.test(value) || /%(?:25)*(?:0[0-9a-f]|1[0-9a-f]|7f|5c|c2%(?:25)*[89][0-9a-f])/i.test(value))
		return null;
	let path = value.split(/[?#]/, 1)[0];
	for (let depth = 0; depth < 5; depth++) {
		if (!/^\/dashboard(?:\/|$)/.test(path) || /[\p{Cc}\\?#]/u.test(path)) return null;
		if (path.includes('//') || path.split('/').some((segment) => segment === '.' || segment === '..')) return null;
		try {
			const next = decodeURIComponent(path);
			if (next === path) return value;
			path = next;
		} catch {
			return null;
		}
	}
	return null;
}

export function explicitDashboardReturnTo(url: typeof page.url): string | null {
	return url.searchParams.getAll('returnTo').length === 1
		? validateDashboardDestination(url.searchParams.get('returnTo'))
		: null;
}

export function dashboardReturnTo(url: typeof page.url): string {
	return (
		(/^\/dashboard(?:\/|$)/.test(url.pathname)
			? validateDashboardDestination(`${url.pathname}${url.search}${url.hash}`)
			: explicitDashboardReturnTo(url)) ?? '/dashboard'
	);
}

export function authRoute(
	path: '/login' | '/register' | '/onboarding' | '/join',
	url: typeof page.url,
	parameters: Record<string, string | null>
): string {
	const query = new URLSearchParams();
	for (const [key, value] of Object.entries(parameters)) {
		if (value) query.set(key, value);
	}
	const destination = dashboardReturnTo(url);
	if (destination !== '/dashboard') query.set('returnTo', destination);
	return `${path}${query.size ? `?${query}` : ''}`;
}

export function authRedirect(status: AuthStatus, url: typeof page.url): string | null {
	const invite = url.pathname.startsWith('/dashboard') ? null : url.searchParams.get('invite');
	if (status === 'signed_out') return '/login';
	if (status === 'expired') return authRoute('/login', url, { expired: '1', invite });
	if (status === 'anonymous') return authRoute('/login', url, { invite });
	if (status === 'onboarding') return authRoute('/onboarding', url, { invite });
	return null;
}

export function resumeDashboard(url: typeof page.url): void {
	window.location.assign(dashboardReturnTo(url));
}
