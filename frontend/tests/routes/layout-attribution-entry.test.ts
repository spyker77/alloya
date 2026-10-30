import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, tick, unmount } from 'svelte';
import Layout from '../../src/routes/+layout.svelte';
import { METRIKA_ID, MetrikaGoal, reachGoal } from '#lib/utils/metrika.js';
import { clearAttribution, getRegistrationAttribution } from '#lib/utils/attribution.js';

const { currentPage, navigation } = await vi.hoisted(async () => {
	const { fromStore, writable } = await import('svelte/store');
	return {
		navigation: { callback: undefined as ((nav: unknown) => void) | undefined },
		currentPage: fromStore(writable({ url: new URL('https://alloya.ru/'), route: { id: '/(website)' } }))
	};
});

vi.mock('$app/navigation', () => ({
	afterNavigate: (callback: (nav: unknown) => void) => {
		navigation.callback = callback;
	}
}));

vi.mock('$app/state', () => ({
	page: {
		get url() {
			return currentPage.current.url;
		},
		get route() {
			return currentPage.current.route;
		}
	}
}));
vi.mock('#lib/stores/auth.svelte.js', () => ({ auth: { init: vi.fn() } }));
vi.mock('#lib/stores/push.svelte.js', () => ({ push: { init: vi.fn() } }));
vi.mock('#lib/stores/theme.svelte.js', () => ({ theme: { init: vi.fn(), resolved: 'light' } }));
vi.mock('svelte-sonner', () => ({ Toaster: () => ({}) }));

let component: ReturnType<typeof mount> | undefined;

async function settle() {
	flushSync();
	await tick();
}

async function show(path: string, routeId: string) {
	currentPage.current = { url: new URL(path, 'https://alloya.ru'), route: { id: routeId } };
	component = mount(Layout, {
		target: document.body,
		props: { children: createRawSnippet(() => ({ render: () => '<span>Page</span>' })) }
	});
	await settle();
	navigation.callback?.({
		to: { ...currentPage.current, route: { id: null } },
		from: null,
		type: 'enter',
		shallow: false
	});
}

beforeEach(() => {
	navigation.callback = undefined;
	localStorage.clear();
	document.cookie = '_ym_uid=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
	vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://yandex.ru/search?text=private');
});

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
	document.querySelectorAll('script[src="https://mc.yandex.ru/metrika/tag.js"]').forEach((script) => script.remove());
	delete (window as Window & { ym?: unknown }).ym;
});

describe('document-entry attribution', () => {
	it.each([
		['/', '/(website)'],
		['/platform', '/(website)/platform'],
		['/register', '/(auth)/register'],
		['/login', '/(auth)/login']
	])('captures a document entry at %s', async (path, routeId) => {
		await show(path, routeId);
		expect(getRegistrationAttribution()).toMatchObject({
			referrer: 'yandex.ru',
			landing_page: path,
			last_landing_page: path
		});
	});

	it('does not recapture the document referrer while navigating across layouts or after registration', async () => {
		await show('/platform?yclid=paid', '/(website)/platform');
		const entry = getRegistrationAttribution();
		for (const [path, routeId] of [
			['/pricing', '/(website)/pricing'],
			['/register', '/(auth)/register']
		]) {
			currentPage.current = { url: new URL(path, 'https://alloya.ru'), route: { id: routeId } };
			await settle();
			expect(getRegistrationAttribution()).toEqual(entry);
		}
		clearAttribution();
		currentPage.current = { url: new URL('https://alloya.ru/'), route: { id: '/(website)' } };
		await settle();
		expect(getRegistrationAttribution()).toBeNull();
	});

	it('does not collect private dashboard entry paths', async () => {
		await show('/dashboard/calls/private-call-id', '/dashboard/calls/[id]');
		expect(getRegistrationAttribution()).toBeNull();
	});
});

it('queues direct registration while the tag loads and keeps one counter across public/auth navigation', async () => {
	await show('/register?yclid=paid&invite=private#secret', '/(auth)/register');
	reachGoal(MetrikaGoal.Registration);
	const ym = (window as Window & { ym?: { a?: unknown[][] } }).ym;
	expect(ym?.a?.filter((entry) => entry[1] === 'init')).toHaveLength(1);
	expect(ym?.a?.find((entry) => entry[1] === 'init')?.[2]).toMatchObject({
		url: 'https://alloya.ru/register?yclid=paid',
		referrer: 'https://yandex.ru'
	});
	expect(ym?.a).toContainEqual([METRIKA_ID, 'reachGoal', 'registration']);
	expect(ym?.a?.find((entry) => entry[1] === 'hit')?.[2]).toBe('https://alloya.ru/register?yclid=paid');
	for (const [path, routeId] of [
		['/pricing', '/(website)/pricing'],
		['/login', '/(auth)/login'],
		['/dashboard/calls/private-id', '/dashboard/calls/[id]'],
		['/', '/(website)']
	]) {
		const from = currentPage.current;
		currentPage.current = { url: new URL(path, 'https://alloya.ru'), route: { id: routeId } };
		navigation.callback?.({ to: currentPage.current, from, type: 'goto', shallow: false });
		await settle();
	}
	expect(document.querySelectorAll('script[src="https://mc.yandex.ru/metrika/tag.js"]')).toHaveLength(1);
	expect(ym?.a?.filter((entry) => entry[1] === 'init')).toHaveLength(1);
	expect(ym?.a?.filter((entry) => entry[1] === 'hit').map((entry) => entry[2])).toEqual([
		'https://alloya.ru/register?yclid=paid',
		'https://alloya.ru/pricing',
		'https://alloya.ru/login',
		'https://alloya.ru/'
	]);
	expect(JSON.stringify(ym?.a)).not.toMatch(/private|secret/);
});

it('bounds campaign parameters and ignores duplicate values while keeping automatic collectors off', async () => {
	await show('/register?yclid=' + '1'.repeat(100) + '&yclid=second&utm_source=' + 'x'.repeat(300), '/(auth)/register');
	const queue = (window as Window & { ym?: { a?: unknown[][] } }).ym?.a;
	expect(queue?.map((entry) => entry[1])).toEqual(['init', 'hit']);
	expect(queue?.[0]?.[2]).toMatchObject({ defer: true, clickmap: false, trackLinks: false, webvisor: false });
	const url = new URL(queue?.[1]?.[2] as string);
	expect(url.searchParams.getAll('yclid')).toEqual(['1'.repeat(64)]);
	expect(url.searchParams.get('utm_source')).toBe('x'.repeat(255));
});

it('does not let a broken tracker interrupt navigation or retry a registration', async () => {
	for (const broken of [
		'broken',
		() => {
			throw new Error('tag failed');
		}
	]) {
		(window as Window & { ym?: unknown }).ym = broken;
		await expect(show('/register', '/(auth)/register')).resolves.toBeUndefined();
		expect(() => reachGoal(MetrikaGoal.Registration)).not.toThrow();
		if (component) await unmount(component);
		component = undefined;
	}
});
