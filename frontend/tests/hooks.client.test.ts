import { expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import { SessionExpiredError } from '#lib/api/client.js';
import { handleError } from '../src/hooks.client';
import { dashboardReturnTo } from '#lib/utils/auth-navigation.js';
import * as m from '#lib/i18n/messages-shared.js';

const { expire } = vi.hoisted(() => ({ expire: vi.fn() }));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: { expire } }));

it.each([
	'/dashboard/calls/12345678-1234-4123-8123-123456789012?t=12#transcript',
	'/onboarding?invite=explicit&returnTo=%2Fdashboard%2Fcalls%3Ft%3D12%23transcript'
])('preserves the failed navigation destination at the real client expiry hook: %s', async (path) => {
	const url = new URL(path, 'https://alloya.example');
	const result = await handleError({
		kind: 'unknown',
		error: new SessionExpiredError('expired'),
		event: { url, params: {}, route: { id: null } }
	});
	expect(result).toEqual({ message: m.auth_sessionexpired() });
	expect(expire).toHaveBeenCalledOnce();
	const [target, options] = vi.mocked(goto).mock.calls[0];
	const next = new URL(String(target), url);
	expect(next.pathname).toBe('/login');
	expect(next.searchParams.get('expired')).toBe('1');
	expect(dashboardReturnTo(next)).toBe(dashboardReturnTo(url));
	expect(next.searchParams.get('invite')).toBe(url.searchParams.get('invite'));
	expect(options).toEqual({ replace: true });
});

it('retains safe app and framework errors without expiring the session', async () => {
	for (const kind of ['app', 'framework'] as const) {
		for (const status of [403, 404]) {
			const error = { status, message: m.errors_pagenotfound() };
			expect(
				await handleError({
					kind,
					error,
					event: { url: new URL('https://alloya.example/dashboard'), params: {}, route: { id: null } }
				})
			).toEqual(error);
		}
	}
	expect(expire).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
});

it('sanitizes unknown errors without treating a status or message as session-expiry authority', async () => {
	for (const error of [new Error('Private failure'), 'Private failure', { status: 401, message: 'Session expired' }]) {
		expect(
			await handleError({
				kind: 'unknown',
				error,
				event: { url: new URL('https://alloya.example/dashboard'), params: {}, route: { id: null } }
			})
		).toEqual({ message: m.errors_unexpectederror() });
	}
	expect(expire).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
});
