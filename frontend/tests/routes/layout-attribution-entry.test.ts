import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, tick, unmount } from 'svelte';
import Layout from '../../src/routes/+layout.svelte';
import { clearAttribution, getRegistrationAttribution } from '#lib/utils/attribution.js';

const { currentPage } = await vi.hoisted(async () => {
	const { fromStore, writable } = await import('svelte/store');
	return { currentPage: fromStore(writable({ url: new URL('https://alloya.ru/'), route: { id: '/(website)' } })) };
});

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
}

beforeEach(() => {
	localStorage.clear();
	document.cookie = '_ym_uid=; expires=Thu, 01 Jan 1970 00:00:00 GMT';
	vi.spyOn(document, 'referrer', 'get').mockReturnValue('https://yandex.ru/search?text=private');
});

afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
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
