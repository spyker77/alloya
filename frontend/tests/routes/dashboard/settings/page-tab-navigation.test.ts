import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { goto } from '$app/navigation';
import { page } from '$app/state';
import SettingsPage from '../../../../src/routes/dashboard/settings/+page.svelte';
import { unsavedChanges } from '#lib/stores/unsaved-changes.svelte.js';
import type { WorkspaceResponse } from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-dashboard.js';

const { mockPageUrl, mockShallowUrl } = await vi.hoisted(async () => {
	const { fromStore, writable } = await import('svelte/store');
	return {
		mockPageUrl: fromStore(writable(new URL('http://localhost/dashboard/settings'))),
		mockShallowUrl: fromStore(writable<URL | null>(null))
	};
});
vi.mock('$app/state', () => ({
	page: {
		get url() {
			return mockPageUrl.current;
		},
		get shallow() {
			return mockShallowUrl.current ? { url: mockShallowUrl.current } : null;
		}
	}
}));
vi.mock('#lib/stores/auth.svelte.js', () => ({
	auth: { state: { user: { id: 'owner', email: 'owner@example.com' } }, activeRole: 'owner' }
}));
vi.mock('#lib/components/settings/index.js', () => {
	const Panel = () => ({});
	return {
		AccountTab: Panel,
		TeamTab: Panel,
		BillingTab: Panel,
		ApiKeysTab: Panel,
		ComplianceTab: Panel,
		NotificationsTab: Panel,
		PartnerTab: Panel
	};
});

const mounted: Record<string, unknown>[] = [];
const pendingNavigations: Promise<void>[] = [];
const workspace: WorkspaceResponse = {
	id: 'workspace',
	name: 'Workspace',
	slug: 'workspace',
	country_code: 'RU',
	billing_currency: 'RUB',
	created_at: '2026-09-07T00:00:00Z',
	updated_at: '2026-09-07T00:00:00Z'
};

async function settle() {
	flushSync();
	await tick();
	await Promise.all(pendingNavigations.splice(0));
	flushSync();
	await tick();
}

async function show() {
	const target = document.createElement('div');
	document.body.append(target);
	mounted.push(mount(SettingsPage, { target, props: { data: { workspace } } }));
	await settle();
	const selected = target.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')!;
	expect(selected.dataset.value).toBe('billing');
	selected.focus();
	selected.click();
	document.documentElement.scrollTop = 480;
	await settle();
	return target;
}

beforeEach(() => {
	unsavedChanges.clearAll();
	mockShallowUrl.current = null;
	mockPageUrl.current = new URL('/dashboard/settings?tab=billing&source=push', window.location.href);
	window.history.replaceState({}, '', page.url.href);
	vi.stubGlobal(
		'ResizeObserver',
		class {
			observe() {}
			unobserve() {}
			disconnect() {}
		}
	);
	vi.mocked(goto).mockImplementation((url, options) => {
		const focused = document.activeElement;
		const navigation = (async () => {
			await tick();
			const destination = new URL(url, window.location.href);
			if (options?.shallow) mockShallowUrl.current = destination;
			else {
				mockPageUrl.current = destination;
				mockShallowUrl.current = null;
			}
			if (options?.replace) window.history.replaceState({}, '', destination.href);
			else window.history.pushState({}, '', destination.href);
			await tick();
			const changedFocus = document.activeElement !== focused && document.activeElement !== document.body;
			if (options?.reset !== false && !changedFocus) {
				document.body.tabIndex = -1;
				document.body.focus({ preventScroll: true });
				document.body.removeAttribute('tabindex');
			}
			if (options?.reset !== false) document.documentElement.scrollTop = 0;
		})();
		pendingNavigations.push(navigation);
		return navigation;
	});
});

afterEach(async () => {
	await settle();
	for (const component of mounted.splice(0)) await unmount(component);
	document.body.replaceChildren();
	document.documentElement.scrollTop = 0;
	vi.unstubAllGlobals();
});

describe('settings tab URL navigation', () => {
	it.each(['checkout=success', 'checkout=fail', 'topup=success', 'topup=fail'])(
		'treats %s as a return hint, never proof of payment',
		async (outcome) => {
			mockPageUrl.current = new URL(`/dashboard/settings?tab=billing&source=push&${outcome}`, window.location.href);
			const target = await show();
			expect(target.textContent).toContain(m.billing_return_check_status());
			expect(target.textContent).not.toContain('Платёж принят');
			expect(target.textContent).not.toContain('Оплата принята');
			expect(page.url.searchParams.has('checkout')).toBe(false);
			expect(page.url.searchParams.has('topup')).toBe(false);
			expect(page.url.searchParams.get('source')).toBe('push');
		}
	);
	it('keeps the latest selection while URL navigation is still pending', async () => {
		const target = await show();
		vi.mocked(goto).mockResolvedValue(undefined);

		for (const [key, expected] of [
			['ArrowRight', 'apikeys'],
			['ArrowRight', 'compliance'],
			['Home', 'account'],
			['End', 'compliance'],
			['ArrowLeft', 'apikeys'],
			['ArrowLeft', 'billing']
		]) {
			document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
			flushSync();
			await tick();
			const selected = target.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]');
			expect(selected?.dataset.value).toBe(expected);
			expect(document.activeElement).toBe(selected);
			const requested = new URL(vi.mocked(goto).mock.lastCall![0], page.url.href);
			expect(requested.searchParams.get('tab')).toBe(expected === 'account' ? null : expected);
		}

		mockShallowUrl.current = new URL(vi.mocked(goto).mock.lastCall![0], page.url.href);
		await settle();
		expect(target.querySelector<HTMLElement>('[aria-selected="true"]')?.dataset.value).toBe('billing');
	});

	it('keeps billing selected when the owner stays with an unsaved spend cap', async () => {
		const target = await show();
		unsavedChanges.set('billing-balance', true);
		target.querySelector<HTMLElement>('[data-value="partner"]')!.click();
		await settle();
		const stay = [...document.querySelectorAll<HTMLButtonElement>('[role=dialog] button')].find(
			(button) => button.textContent?.trim() === 'Остаться'
		);
		expect(stay).toBeDefined();
		stay!.click();
		await settle();
		expect(target.querySelector<HTMLElement>('[aria-selected=true]')?.dataset.value).toBe('billing');
		expect(window.location.search).toContain('tab=billing');
	});

	it('keeps repeated keyboard navigation on the selected tab after each URL update', async () => {
		const target = await show();
		const historyLength = window.history.length;
		const loadedUrl = page.url.href;
		for (const [key, expected] of [
			['ArrowRight', 'apikeys'],
			['ArrowRight', 'compliance'],
			['ArrowLeft', 'apikeys'],
			['Home', 'account'],
			['End', 'compliance']
		]) {
			document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
			await settle();
			expect(mockShallowUrl.current?.searchParams.get('tab')).toBe(expected === 'account' ? null : expected);
			expect(mockShallowUrl.current?.searchParams.get('source')).toBe('push');
			expect(window.location.href).toBe(mockShallowUrl.current?.href);
			expect(page.url.href).toBe(loadedUrl);
			const selected = target.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]');
			expect(selected?.dataset.value).toBe(expected);
			expect(document.activeElement).toBe(selected);
			expect(document.documentElement.scrollTop).toBe(480);
			expect(window.history.length).toBe(historyLength);
		}
	});

	it('models the router default focus and scroll reset when reset is not disabled', async () => {
		await show();
		await goto(page.url.href, { replace: true });
		await settle();
		expect(document.activeElement).toBe(document.body);
		expect(document.documentElement.scrollTop).toBe(0);
	});
});
