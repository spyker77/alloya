import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, tick, unmount } from 'svelte';
import { goto } from '$app/navigation';
import AuthLayout from '../../../src/routes/(auth)/+layout.svelte';
import Login from '../../../src/routes/(auth)/login/+page.svelte';
import Onboarding from '../../../src/routes/(auth)/onboarding/+page.svelte';
import Join from '../../../src/routes/(auth)/join/+page.svelte';
import Register from '../../../src/routes/(auth)/register/+page.svelte';
import { dashboardReturnTo, resumeDashboard } from '#lib/utils/auth-navigation.js';
import * as m from '#lib/i18n/messages-shared.js';
import { createMockUser } from '../../setup';

const { state, pageUrl, login, register, joinWorkspace, createWorkspace, switchWorkspace, logout } = await vi.hoisted(
	async () => {
		const { fromStore, writable } = await import('svelte/store');
		return {
			state: fromStore(
				writable({
					status: 'anonymous',
					isAuthenticated: false,
					hasWorkspace: false,
					user: null as ReturnType<typeof createMockUser> | null
				})
			),
			pageUrl: fromStore(writable(new URL('http://localhost/login'))),
			login: vi.fn(),
			register: vi.fn(),
			joinWorkspace: vi.fn(),
			createWorkspace: vi.fn(),
			switchWorkspace: vi.fn(),
			logout: vi.fn()
		};
	}
);
vi.mock('$app/state', () => ({
	page: {
		get url() {
			return pageUrl.current;
		}
	}
}));
vi.mock('#lib/stores/auth.svelte.js', () => ({
	auth: {
		get state() {
			return { ...state.current, isLoading: state.current.status === 'loading' };
		},
		login,
		register,
		joinWorkspace,
		createWorkspace,
		switchWorkspace,
		logout,
		init: async () => {
			state.current = { ...state.current, status: 'anonymous' };
		}
	}
}));
vi.mock('#lib/utils/auth-navigation.js', async (original) => ({
	...(await original<typeof import('#lib/utils/auth-navigation.js')>()),
	resumeDashboard: vi.fn()
}));
vi.mock('#lib/components/ui/voice-orb/VoiceOrb.svelte', () => ({ default: () => ({}) }));

const DESTINATION = '/dashboard/calls/12345678-1234-4123-8123-123456789012?t=12#transcript';
const mounted: Record<string, unknown>[] = [];
const user = createMockUser();
async function settle() {
	flushSync();
	await tick();
	await Promise.resolve();
	flushSync();
	await tick();
}
async function show(component: typeof Login | typeof Onboarding | typeof Join | typeof Register, path: string) {
	pageUrl.current = new URL(path, 'http://localhost');
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(component, { target }));
	await settle();
	return target;
}
async function submit(target: HTMLElement) {
	target.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	await settle();
}
function authenticated(memberships = user.memberships) {
	state.current = {
		status: 'authenticated',
		isAuthenticated: true,
		hasWorkspace: true,
		user: { ...user, memberships }
	};
}
beforeEach(() => {
	state.current = { status: 'anonymous', isAuthenticated: false, hasWorkspace: false, user: null };
	login.mockImplementation(async () => authenticated());
	register.mockImplementation(async () => authenticated());
	joinWorkspace.mockImplementation(async () => authenticated());
	createWorkspace.mockImplementation(async () => authenticated());
	switchWorkspace.mockResolvedValue(undefined);
	logout.mockImplementation(async () => {
		state.current = { status: 'signed_out', isAuthenticated: false, hasWorkspace: false, user: null };
	});
});
afterEach(async () => {
	for (const instance of mounted.splice(0)) await unmount(instance);
	document.body.innerHTML = '';
});

it('login resumes the exact call moment with a document reload', async () => {
	const target = await show(Login, `/login?returnTo=${encodeURIComponent(DESTINATION)}`);
	await submit(target);
	expect(login).toHaveBeenCalledOnce();
	expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe(DESTINATION);
});

it.each([
	[Register, '/register', m.auth_createaccount()],
	[Login, '/login', m.auth_signin()],
	[Onboarding, '/onboarding', m.auth_onboarding_title()],
	[Join, '/join', m.settings_joinworkspacetitle()]
] as const)('sets the destination title after a marketing-page handoff to %s %s', async (component, path, title) => {
	document.title = 'Previous marketing page';
	const target = await show(component, path);
	expect(document.title).toBe(`${title} · ${m.meta_titlesuffix()}`);
	if (path === '/register') expect(target.textContent).toContain(m.auth_registersubtitle());
});

it('focuses missing registration consent and submits only after the same control is checked', async () => {
	const target = await show(Register, '/register');
	for (const [id, value] of [
		['email', 'mobile@example.com'],
		['password', 'LocalTouch0+'],
		['confirmPassword', 'LocalTouch0+']
	]) {
		const input = target.querySelector<HTMLInputElement>(`#${id}`)!;
		input.value = value;
		input.dispatchEvent(new Event('input', { bubbles: true }));
	}
	await settle();
	await submit(target);
	const consent = target.querySelector<HTMLButtonElement>('[role="checkbox"]')!;
	expect(target.textContent).toContain(m.auth_consent_required());
	expect(document.activeElement).toBe(consent);
	expect(register).not.toHaveBeenCalled();
	consent.click();
	await settle();
	await submit(target);
	expect(register).toHaveBeenCalledExactlyOnceWith(
		expect.objectContaining({
			email: 'mobile@example.com',
			pdConsent: true,
			marketingConsent: false
		})
	);
	expect(resumeDashboard).toHaveBeenCalledOnce();
});

it('the shared auth layout blocks clicks during initialization and enables the real login handler afterward', async () => {
	state.current = { ...state.current, status: 'loading' };
	pageUrl.current = new URL(`/login?returnTo=${encodeURIComponent(DESTINATION)}`, 'http://localhost');
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(
		mount(AuthLayout, {
			target,
			props: {
				children: createRawSnippet(() => ({
					render: () => '<div></div>',
					setup: (element) => {
						mounted.push(mount(Login, { target: element }));
					}
				}))
			}
		})
	);
	await settle();
	const button = target.querySelector<HTMLButtonElement>('button[type="submit"]')!;
	const form = target.querySelector('form')!;
	form.noValidate = true;
	expect(target.querySelector('fieldset')?.classList.contains('min-w-0')).toBe(true);
	expect(button.matches(':disabled')).toBe(true);
	expect([...target.querySelectorAll('input')].every((input) => input.matches(':disabled'))).toBe(true);
	button.click();
	await settle();
	expect(login).not.toHaveBeenCalled();
	state.current = { ...state.current, status: 'anonymous' };
	await settle();
	expect(button.matches(':disabled')).toBe(false);
	button.click();
	await settle();
	expect(login).toHaveBeenCalledOnce();
	expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe(DESTINATION);
});

it('zero memberships carry the destination into onboarding', async () => {
	login.mockImplementation(async () => {
		state.current = {
			status: 'onboarding',
			isAuthenticated: true,
			hasWorkspace: false,
			user: { ...user, memberships: [] }
		};
	});
	const target = await show(Login, `/login?returnTo=${encodeURIComponent(DESTINATION)}`);
	await submit(target);
	const next = new URL(String(vi.mocked(goto).mock.calls.at(-1)![0]), 'http://localhost');
	expect(next.pathname).toBe('/onboarding');
	expect(dashboardReturnTo(next)).toBe(DESTINATION);
});

it('login/register back links preserve invitation and call destination, not arbitrary auth data', async () => {
	const target = await show(
		Register,
		`/register?invite=explicit&returnTo=${encodeURIComponent(DESTINATION)}&token=not-forwarded`
	);
	const link = target.querySelector<HTMLAnchorElement>('a[href^="/login"]')!;
	const next = new URL(link.href);
	expect(next.searchParams.get('invite')).toBe('explicit');
	expect(next.searchParams.has('token')).toBe(false);
	expect(dashboardReturnTo(next)).toBe(DESTINATION);
});

it('hostile return input falls back to the dashboard after real login submission', async () => {
	const target = await show(Login, '/login?returnTo=%2F%2Fevil.example%2Fdashboard');
	await submit(target);
	expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe('/dashboard');
});

it('a failed invitation preserves the destination at the join handoff', async () => {
	joinWorkspace.mockRejectedValue(new Error('Invite unavailable'));
	const target = await show(Login, `/login?invite=invitation&returnTo=${encodeURIComponent(DESTINATION)}`);
	await submit(target);
	const next = new URL(String(vi.mocked(goto).mock.calls.at(-1)![0]), 'http://localhost');
	expect(next.pathname).toBe('/join');
	expect(next.searchParams.get('invite')).toBe('invitation');
	expect(dashboardReturnTo(next)).toBe(DESTINATION);
	expect(resumeDashboard).not.toHaveBeenCalled();
});

it('logged-out join links and authenticated failed-invite back link retain the destination', async () => {
	const target = await show(Join, `/join?invite=invitation&returnTo=${encodeURIComponent(DESTINATION)}`);
	for (const path of ['/login', '/register']) {
		const link = target.querySelector<HTMLAnchorElement>(`a[href^="${path}"]`)!;
		expect(new URL(link.href).searchParams.get('invite')).toBe('invitation');
		expect(dashboardReturnTo(new URL(link.href))).toBe(DESTINATION);
	}
	joinWorkspace.mockRejectedValue(new Error('Invite unavailable'));
	authenticated();
	await settle();
	await vi.waitFor(() => expect(target.textContent).toContain('Invite unavailable'));
	expect(joinWorkspace).toHaveBeenCalledOnce();
	expect(target.querySelector<HTMLAnchorElement>('a[href^="/dashboard"]')?.getAttribute('href')).toBe(DESTINATION);
});

it('explicit onboarding logout discards the return destination', async () => {
	state.current = {
		status: 'onboarding',
		isAuthenticated: true,
		hasWorkspace: false,
		user: { ...user, memberships: [] }
	};
	const target = await show(Onboarding, `/onboarding?returnTo=${encodeURIComponent(DESTINATION)}`);
	const button = [...target.querySelectorAll('button')].find(
		(button) => button.textContent?.trim() === m.nav_logout()
	)!;
	button.click();
	await settle();
	expect(logout).toHaveBeenCalledOnce();
	expect(vi.mocked(goto).mock.calls.every(([path]) => path === '/login')).toBe(true);
	expect(resumeDashboard).not.toHaveBeenCalled();
});

it('multiple memberships require an explicit selection and reload only after a successful switch', async () => {
	const second = createMockUser().memberships[0];
	second.workspace.name = 'Second workspace';
	login.mockImplementation(async () => authenticated([...user.memberships, second]));
	const target = await show(Login, `/login?returnTo=${encodeURIComponent(DESTINATION)}`);
	await submit(target);
	expect(target.textContent).toContain(m.auth_choose_workspace_title());
	expect(switchWorkspace).not.toHaveBeenCalled();
	expect(resumeDashboard).not.toHaveBeenCalled();
	let resolve!: () => void;
	switchWorkspace.mockImplementation(
		() =>
			new Promise<void>((done) => {
				resolve = done;
			})
	);
	const button = [...target.querySelectorAll('button')].find(
		(button) => button.textContent?.trim() === second.workspace.name
	)!;
	button.click();
	await settle();
	expect(switchWorkspace).toHaveBeenCalledExactlyOnceWith(second.workspace.id);
	expect([...target.querySelectorAll('button')].every((button) => button.disabled)).toBe(true);
	expect(resumeDashboard).not.toHaveBeenCalled();
	resolve();
	await settle();
	expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe(DESTINATION);
});

it.each([false, true])(
	'an existing session can choose a workspace without logging in again (late init: %s)',
	async (late) => {
		const second = createMockUser().memberships[0];
		second.workspace.name = 'Recovery workspace';
		if (!late) authenticated([...user.memberships, second]);
		const target = await show(Login, `/login?returnTo=${encodeURIComponent(DESTINATION)}`);
		if (late) {
			expect(target.querySelector('form')).not.toBeNull();
			authenticated([...user.memberships, second]);
			await settle();
		}
		expect(target.textContent).toContain(m.auth_choose_workspace_title());
		expect(target.querySelector('input[type="password"]')).toBeNull();
		expect(login).not.toHaveBeenCalled();
		expect(switchWorkspace).not.toHaveBeenCalled();
		[...target.querySelectorAll('button')]
			.find((button) => button.textContent?.trim() === second.workspace.name)!
			.click();
		await settle();
		expect(switchWorkspace).toHaveBeenCalledExactlyOnceWith(second.workspace.id);
		expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe(DESTINATION);
	}
);

it.each([
	['anonymous', `?returnTo=${encodeURIComponent(DESTINATION)}`],
	['authenticated', ''],
	['authenticated', '?returnTo=%2F%2Fevil.example'],
	['authenticated', '?returnTo=%2Fdashboard%2F..%2Flogin'],
	['authenticated', `?returnTo=${encodeURIComponent(DESTINATION)}&returnTo=/dashboard`],
	['authenticated', `?returnTo=${encodeURIComponent(DESTINATION)}&invite=explicit`],
	['single', `?returnTo=${encodeURIComponent(DESTINATION)}`]
])('does not bypass login or invite intent for %s %s', async (status, search) => {
	if (status === 'authenticated') authenticated([...user.memberships, createMockUser().memberships[0]]);
	if (status === 'single') authenticated();
	const target = await show(Login, `/login${search}`);
	expect(target.querySelector('form')).not.toBeNull();
	expect(target.textContent).not.toContain(m.auth_choose_workspace_title());
	expect(login).not.toHaveBeenCalled();
	expect(switchWorkspace).not.toHaveBeenCalled();
	expect(resumeDashboard).not.toHaveBeenCalled();
});

it('failed workspace selection stays retryable, and chooser logout clears the handoff', async () => {
	login.mockImplementation(async () => authenticated([...user.memberships, createMockUser().memberships[0]]));
	const target = await show(Login, `/login?returnTo=${encodeURIComponent(DESTINATION)}`);
	await submit(target);
	switchWorkspace.mockRejectedValue(new Error('Selection unavailable'));
	target.querySelector('button')!.click();
	await settle();
	expect(target.textContent).toContain('Selection unavailable');
	expect(target.querySelector('button')!.disabled).toBe(false);
	expect(resumeDashboard).not.toHaveBeenCalled();
	[...target.querySelectorAll('button')].find((button) => button.textContent?.trim() === m.nav_logout())!.click();
	await settle();
	expect(goto).toHaveBeenLastCalledWith('/login', { replace: true });
	expect(target.querySelector('form')).not.toBeNull();
});

it('successful explicit invitation bypasses workspace choice even with multiple memberships', async () => {
	joinWorkspace.mockImplementation(async () => authenticated([...user.memberships, createMockUser().memberships[0]]));
	const target = await show(Login, `/login?invite=explicit&returnTo=${encodeURIComponent(DESTINATION)}`);
	await submit(target);
	expect(joinWorkspace).toHaveBeenCalledExactlyOnceWith('explicit');
	expect(switchWorkspace).not.toHaveBeenCalled();
	expect(target.textContent).not.toContain(m.auth_choose_workspace_title());
	expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe(DESTINATION);
});

it('onboarding resumes after creating a workspace and keeps invite intent on session expiry', async () => {
	state.current = {
		status: 'onboarding',
		isAuthenticated: true,
		hasWorkspace: false,
		user: { ...user, memberships: [] }
	};
	const target = await show(Onboarding, `/onboarding?returnTo=${encodeURIComponent(DESTINATION)}`);
	const input = target.querySelector<HTMLInputElement>('#workspace-name')!;
	input.value = 'New workspace';
	input.dispatchEvent(new Event('input', { bubbles: true }));
	await submit(target);
	expect(createWorkspace).toHaveBeenCalledExactlyOnceWith('New workspace');
	expect(dashboardReturnTo(vi.mocked(resumeDashboard).mock.calls[0][0])).toBe(DESTINATION);
	state.current = { ...state.current, status: 'expired', hasWorkspace: false, isAuthenticated: false };
	await settle();
	const next = new URL(String(vi.mocked(goto).mock.calls.at(-1)![0]), 'http://localhost');
	expect(next.pathname).toBe('/login');
	expect(next.searchParams.get('expired')).toBe('1');
	expect(dashboardReturnTo(next)).toBe(DESTINATION);
});
