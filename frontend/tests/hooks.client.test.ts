import { expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import { SessionExpiredError } from '$lib/api/client';
import { handleError } from '../src/hooks.client';
import { dashboardReturnTo } from '$lib/utils/auth-navigation';

const { expire } = vi.hoisted(() => ({ expire: vi.fn() }));
vi.mock('$lib/stores/auth.svelte', () => ({ auth: { expire } }));

it.each([
	'/dashboard/calls/12345678-1234-4123-8123-123456789012?t=12#transcript',
	'/onboarding?invite=explicit&returnTo=%2Fdashboard%2Fcalls%3Ft%3D12%23transcript'
])('preserves the failed navigation destination at the real client expiry hook: %s', async (path) => {
	const url = new URL(path, 'https://alloya.example');
	await handleError({
		error: new SessionExpiredError('expired'),
		event: { url },
		status: 401,
		message: 'Expired'
	} as Parameters<typeof handleError>[0]);
	expect(expire).toHaveBeenCalledOnce();
	const [target, options] = vi.mocked(goto).mock.calls[0];
	const next = new URL(String(target), url);
	expect(next.pathname).toBe('/login');
	expect(next.searchParams.get('expired')).toBe('1');
	expect(dashboardReturnTo(next)).toBe(dashboardReturnTo(url));
	expect(next.searchParams.get('invite')).toBe(url.searchParams.get('invite'));
	expect(options?.replaceState).toBe(true);
});
