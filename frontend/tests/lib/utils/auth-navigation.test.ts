import { describe, expect, it } from 'vitest';
import type { page } from '$app/state';
import {
	authRedirect,
	authRoute,
	dashboardReturnTo,
	validateDashboardDestination
} from '#lib/utils/auth-navigation.js';

const DESTINATION = '/dashboard/calls/12345678-1234-4123-8123-123456789012?t=12&source=push#transcript';

describe('dashboard return destination', () => {
	it.each([
		'/dashboard',
		'/dashboard/',
		DESTINATION,
		'/dashboard/calls?search=%D0%A2%D0%B5%D1%81%D1%82',
		'/dashboard/calls?search=50%25',
		'/dashboard/calls?search=50%',
		'/dashboard/calls?search=%D0%A1%D0%BA%D0%B8%D0%B4%D0%BA%D0%B0%2050%25#50%25',
		'/dashboard/calls?search=Скидка+50%25&filter=%D0%98%D0%BC%D1%8F',
		'/dashboard/calls?search=%2F..%2F%3F%23%25',
		'/dashboard/calls?search=%252f%252e%252e#%3F%23%25'
	])('retains %s', (path) => {
		expect(validateDashboardDestination(path)).toBe(path);
	});
	it.each([
		null,
		'',
		'https://evil.example/dashboard',
		'//evil.example/dashboard',
		'/\\evil.example/dashboard',
		'dashboard/calls',
		'/login',
		'/dashboard-other',
		'/dashboard/../login',
		'/dashboard/./calls',
		'/dashboard/%2e%2E/login',
		'/dashboard/%252e%252e/login',
		'/dashboard/%2f../login',
		'/dashboard//evil.example',
		'/dashboard/\\evil.example',
		'/dashboard/%255cevil.example',
		'/dashboard?x=\n',
		'/dashboard#%0d%0aevil',
		'/dashboard?x=%2500',
		'/dashboard/%3f/../login',
		'/dashboard/calls?search=%255c',
		'/dashboard/calls?search=%0a',
		'/dashboard/calls?search=%c2%85',
		'/dashboard?x=' + 'a'.repeat(2048),
		'/dashboard/\u0085',
		' /dashboard',
		'/dashboard/%25252525252e%25252525252e/login'
	])('refuses hostile or unbounded input %s', (path) => {
		expect(validateDashboardDestination(path)).toBeNull();
	});
	it('round-trips the local destination across invitation and onboarding handoffs without nested auth URLs', () => {
		const source: typeof page.url = new URL(DESTINATION, 'https://alloya.example');
		const original = source.href;
		for (const route of ['/login', '/register', '/join', '/onboarding'] as const) {
			const target = new URL(authRoute(route, source, { invite: 'code&not=a-query' }), source.href);
			expect(target.searchParams.get('invite')).toBe('code&not=a-query');
			expect(dashboardReturnTo(target)).toBe(DESTINATION);
			expect(authRoute('/login', target, {})).toBe(authRoute('/login', source, {}));
		}
		expect(source.href).toBe(original);
	});
	it('ignores duplicate return parameters and does not copy other auth query data', () => {
		const url = new URL('https://alloya.example/login?returnTo=/dashboard/calls&returnTo=//evil.example&token=secret');
		expect(dashboardReturnTo(url)).toBe('/dashboard');
		expect(authRoute('/register', url, {})).toBe('/register');
	});
	it('distinguishes initial anonymous and expiry from explicit logout', () => {
		const url = new URL(DESTINATION, 'https://alloya.example');
		expect(authRedirect('anonymous', url)).toBe(authRoute('/login', url, {}));
		expect(authRedirect('expired', url)).toBe(authRoute('/login', url, { expired: '1' }));
		expect(authRedirect('onboarding', url)).toBe(authRoute('/onboarding', url, {}));
		expect(authRedirect('signed_out', url)).toBe('/login');
		for (const state of ['loading', 'authenticated', 'unreachable'] as const)
			expect(authRedirect(state, url)).toBeNull();
	});
});
