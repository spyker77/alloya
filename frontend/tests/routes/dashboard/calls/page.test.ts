import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { goto, invalidate } from '$app/navigation';
import { page } from '$app/state';
import * as api from '#lib/api/generated/index.js';
import type { CallSummaryResponse } from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-shared.js';
import * as mDashboard from '#lib/i18n/messages-dashboard.js';
import Calls from '../../../../src/routes/dashboard/calls/+page.svelte';
import { load } from '../../../../src/routes/dashboard/calls/+page';
import { load as loadMetadata } from '../../../../src/routes/dashboard/calls/+layout';

const mockPage = vi.hoisted(() => ({ url: new URL('http://localhost/dashboard/calls'), state: {} }));
vi.mock('$app/state', () => ({ page: mockPage }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), invalidate: vi.fn() }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	listCalls: vi.fn(),
	listAssistants: vi.fn(),
	getAnalyticsSummary: vi.fn(),
	cancelCall: vi.fn(),
	hangupCall: vi.fn()
}));

const DATE = '2026-09-10T00:00:00Z';
const call: CallSummaryResponse = {
	id: 'call',
	direction: 'incoming',
	called_number: '+79991234567',
	outgoing_number: '+79997654321',
	status: 'completed',
	call_sid: null,
	sentiment: 'negative',
	sentiment_score: null,
	outcome: null,
	duration: 65,
	billed_cost: null,
	currency: 'RUB',
	scheduled_at: null,
	started_at: DATE,
	ended_at: DATE,
	assistant_id: null,
	assistant_name: null,
	team_id: null,
	created_at: DATE,
	updated_at: DATE,
	end_call_reason: null,
	outcome_summary: null,
	outcome_extracted_data: null,
	client_reference: null,
	campaign_id: null,
	parent_call_id: null,
	match: { field: 'transcript', snippet: 'test', audio_offset_ms: 1000 }
};
let component: ReturnType<typeof Calls> | undefined;
let target: HTMLDivElement;
type CallsMetadata = Awaited<ReturnType<typeof loadMetadata>>;
type CallsData = Awaited<ReturnType<typeof load>> & CallsMetadata;
let metadata: CallsMetadata;
let routeData: ReturnType<typeof writable<CallsData>>;
const depends: Parameters<typeof load>[0]['depends'] = vi.fn();
async function loaded(url: typeof page.url) {
	return {
		...metadata,
		...(await load({ url, depends } as Parameters<typeof load>[0]))
	};
}
async function loadedMetadata(id: '/dashboard/calls' | '/dashboard/calls/[id]') {
	return await loadMetadata({ route: { id }, depends } as Parameters<typeof loadMetadata>[0]);
}
async function show() {
	metadata = await loadedMetadata('/dashboard/calls');
	routeData = writable(await loaded(page.url));
	mountPage();
}
function mountPage() {
	const loaded = fromStore(routeData);
	component = mount(Calls, {
		target,
		props: {
			get data() {
				return loaded.current;
			}
		},
		intro: false
	});
	flushSync();
}
beforeEach(() => {
	mockPage.url = new URL(
		'http://localhost/dashboard/calls?sentiment=negative&page=2&page_size=50&assistant_id=assistant'
	);
	mockPage.state = {};
	target = document.createElement('div');
	document.body.append(target);
	vi.mocked(api.listCalls).mockImplementation(async (options) => ({
		items: [call],
		total: 120,
		page: options!.query!.page!,
		page_size: options!.query!.page_size!
	}));
	vi.mocked(api.listAssistants).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 });
	vi.mocked(api.getAnalyticsSummary).mockResolvedValue({ total_calls: 120 } as api.GetAnalyticsSummaryResponse);
	vi.mocked(invalidate).mockImplementation(async () => {
		metadata = await loadedMetadata('/dashboard/calls');
		routeData.update((data) => ({ ...data, ...metadata }));
		flushSync();
	});
	vi.mocked(goto).mockImplementation(async (destination, options) => {
		const url = new URL(destination, page.url.href);
		if (url.pathname !== '/dashboard/calls') return;
		mockPage.state = options?.state ?? {};
		if (options?.shallow) {
			mockPage.url = url;
			flushSync();
			return;
		}
		const next = await loaded(url);
		mockPage.url = url;
		routeData.set(next);
		flushSync();
	});
});
afterEach(async () => {
	if (component) await unmount(component);
	component = undefined;
	document.body.replaceChildren();
});

it('loads only filtered rows on each page navigation, without fetching workspace metadata', async () => {
	for (const query of ['', '?search=7999', '?sentiment=negative', '?page=2&page_size=50']) {
		await load({ url: new URL(`http://localhost/dashboard/calls${query}`), depends } as Parameters<typeof load>[0]);
	}
	expect(api.listCalls).toHaveBeenCalledTimes(4);
	expect(api.listAssistants).not.toHaveBeenCalled();
	expect(api.getAnalyticsSummary).not.toHaveBeenCalled();
});

it('loads every assistant page only for the list layout, skipping direct detail and propagating metadata failure', async () => {
	vi.mocked(api.listAssistants).mockImplementation(async (options) => {
		const page = options!.query!.page!;
		return {
			items: Array.from({ length: page === 3 ? 1 : 100 }, (_, index) => ({
				id: `${page}-${index}`,
				name: `Agent ${page}-${index}`
			})) as api.AssistantResponse[],
			total: 201,
			page,
			page_size: 100
		};
	});
	expect(await loadedMetadata('/dashboard/calls/[id]')).toEqual({ assistants: [], summary: null });
	expect(api.listAssistants).not.toHaveBeenCalled();
	expect(api.getAnalyticsSummary).not.toHaveBeenCalled();
	expect(depends).not.toHaveBeenCalled();
	const first = await loadedMetadata('/dashboard/calls');
	expect(first.assistants).toHaveLength(201);
	expect(first.assistants.at(-1)?.id).toBe('3-0');
	expect(api.listAssistants).toHaveBeenCalledTimes(3);
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(1);
	expect(depends).toHaveBeenCalledExactlyOnceWith('alloya:calls-metadata');
	await loadedMetadata('/dashboard/calls/[id]');
	expect(api.listAssistants).toHaveBeenCalledTimes(3);
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(1);
	vi.mocked(api.getAnalyticsSummary).mockRejectedValueOnce(new Error('metadata unavailable'));
	await expect(loadedMetadata('/dashboard/calls')).rejects.toThrow('metadata unavailable');
	expect((await loadedMetadata('/dashboard/calls')).summary?.total_calls).toBe(120);
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(3);
});

it('loads sentiment and validates pagination, then preserves the same filters and size on the next page', async () => {
	await show();
	expect(target.querySelector('#needs-action-check')).toBeNull();
	expect(vi.mocked(api.listCalls).mock.calls[0][0]!.query).toMatchObject({
		page: 2,
		page_size: 50,
		sentiment: 'negative',
		assistant_id: 'assistant'
	});
	expect(target.textContent).toContain(m.pagination_showing({ from: 51, to: 100, total: 120 }));
	expect(target.textContent).toContain(m.pagination_page({ current: 2, total: 3 }));
	target.querySelector<HTMLButtonElement>(`[aria-label="${m.pagination_nextpage()}"]`)!.click();
	await vi.waitFor(() => expect(api.listCalls).toHaveBeenCalledTimes(2));
	expect(vi.mocked(api.listCalls).mock.calls[1][0]!.query).toMatchObject({
		page: 3,
		page_size: 50,
		sentiment: 'negative',
		assistant_id: 'assistant'
	});
	expect(page.url.searchParams.get('sentiment')).toBe('negative');
	expect(page.url.searchParams.get('page_size')).toBe('50');
	for (const invalid of ['0', '-1', 'NaN', '1.5', 'Infinity']) {
		await loaded(new URL(`http://localhost/dashboard/calls?page=${invalid}&page_size=${invalid}`));
		expect(vi.mocked(api.listCalls).mock.lastCall![0]!.query).toMatchObject({ page: 1, page_size: 20 });
	}
	await loaded(new URL('http://localhost/dashboard/calls?page_size=101'));
	expect(vi.mocked(api.listCalls).mock.lastCall![0]!.query!.page_size).toBe(20);
	expect(api.listCalls).toHaveBeenCalledTimes(8);
	expect(api.listAssistants).toHaveBeenCalledTimes(1);
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(1);
	expect(invalidate).not.toHaveBeenCalled();
});

it('refreshes metadata and rows once after each call mutation', async () => {
	for (const status of ['queued', 'scheduled', 'processing'] as const) {
		let finished = false;
		const finalStatus = status === 'processing' ? 'completed' : 'cancelled';
		vi.mocked(api.listCalls).mockImplementation(async () => ({
			items: [{ ...call, status: finished ? finalStatus : status }],
			total: 1,
			page: 1,
			page_size: 20
		}));

		vi.mocked(api.getAnalyticsSummary).mockImplementation(
			async () => ({ total_calls: 1, completed_calls: finished ? 1 : 0 }) as api.GetAnalyticsSummaryResponse
		);

		const action = status === 'processing' ? api.hangupCall : api.cancelCall;
		vi.mocked(action).mockImplementationOnce(async () => {
			finished = true;
			return undefined;
		});
		await show();
		const rowCount = vi.mocked(api.listCalls).mock.calls.length;
		const metadataCount = vi.mocked(api.getAnalyticsSummary).mock.calls.length;
		const label = status === 'processing' ? mDashboard.calls_details_hangup() : mDashboard.calls_details_cancelcall();
		const finalLabel =
			status === 'processing' ? mDashboard.calls_status_completed() : mDashboard.calls_status_cancelled();
		const button = [...target.querySelectorAll<HTMLButtonElement>('button')].find(
			(button) => button.textContent?.trim() === label
		)!;
		expect(button).toBeDefined();
		button.click();
		await vi.waitFor(() => expect(target.querySelector('tbody tr')?.textContent).toContain(finalLabel));
		expect(
			vi.mocked(goto).mock.calls.every(([href]) => new URL(href, page.url.href).pathname === '/dashboard/calls')
		).toBe(true);
		expect(action).toHaveBeenLastCalledWith({ path: { call_id: call.id }, throwOnError: true });
		expect(invalidate).toHaveBeenLastCalledWith('alloya:calls-metadata');
		expect(api.listCalls).toHaveBeenCalledTimes(rowCount + 1);
		expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(metadataCount + 1);
		expect(api.listAssistants).toHaveBeenCalledTimes(metadataCount + 1);
		await unmount(component!);
		component = undefined;
	}
});

it('refreshes metadata on a failed row-request retry without charging the failed filter navigation', async () => {
	await show();
	vi.mocked(api.listCalls).mockRejectedValueOnce(new Error('rows unavailable'));
	target.querySelector<HTMLButtonElement>(`[aria-label="${m.pagination_nextpage()}"]`)!.click();
	await vi.waitFor(() => expect(target.textContent).toContain('rows unavailable'));
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(1);
	const retry = [...target.querySelectorAll<HTMLButtonElement>('button')].find(
		(button) => button.textContent?.trim() === m.common_retry()
	)!;
	retry.click();
	await vi.waitFor(() => expect(target.textContent).not.toContain('rows unavailable'));
	expect(api.listCalls).toHaveBeenCalledTimes(3);
	expect(api.listAssistants).toHaveBeenCalledTimes(2);
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(2);
	expect(invalidate).toHaveBeenCalledExactlyOnceWith('alloya:calls-metadata');
});

it('shows the first call after leaving an empty list and re-entering from detail', async () => {
	vi.mocked(api.getAnalyticsSummary).mockResolvedValueOnce({ total_calls: 0 } as api.GetAnalyticsSummaryResponse);
	vi.mocked(api.listCalls).mockResolvedValueOnce({ items: [], total: 0, page: 1, page_size: 20 });
	await show();
	expect(target.textContent).toContain(mDashboard.calls_nocalls());
	expect(target.querySelector('#search')).toBeNull();
	await unmount(component!);
	component = undefined;
	await loadedMetadata('/dashboard/calls/[id]');
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(1);
	vi.mocked(api.getAnalyticsSummary).mockResolvedValueOnce({ total_calls: 1 } as api.GetAnalyticsSummaryResponse);
	vi.mocked(api.listCalls).mockResolvedValueOnce({ items: [call], total: 1, page: 1, page_size: 20 });
	await show();
	expect(target.textContent).not.toContain(mDashboard.calls_nocalls());
	expect(target.querySelector('a[href="/dashboard/calls/call?t=1000"]')).not.toBeNull();
	expect(target.querySelector('#search')).not.toBeNull();
	expect(api.listCalls).toHaveBeenCalledTimes(2);
	expect(api.listAssistants).toHaveBeenCalledTimes(2);
	expect(api.getAnalyticsSummary).toHaveBeenCalledTimes(2);
});

it('keeps real card and table links, reserving origin state for ordinary same-tab navigation', async () => {
	await show();
	let intercepted = false;
	target.addEventListener('click', (event) => {
		intercepted = event.defaultPrevented;
		event.preventDefault();
	});
	const href = '/dashboard/calls/call?t=1000';
	const links = [...target.querySelectorAll<HTMLAnchorElement>(`a[href="${href}"]`)];
	expect(links).toHaveLength(9);
	for (const link of links) {
		for (const init of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }]) {
			const event = new MouseEvent('click', { bubbles: true, cancelable: true, ...init });
			link.dispatchEvent(event);
			expect(intercepted).toBe(false);
			expect(goto).not.toHaveBeenCalled();
		}
		const event = new MouseEvent('click', { bubbles: true, cancelable: true });
		link.dispatchEvent(event);
		expect(intercepted).toBe(true);
		expect(goto).toHaveBeenCalledExactlyOnceWith(href, {
			state: { callsListOrigin: { href: page.url.pathname + page.url.search, callId: 'call' } }
		});
		vi.mocked(goto).mockClear();
	}
	const row = target.querySelector<HTMLElement>('tbody tr')!;
	expect(row.getAttribute('role')).toBeNull();
	expect(row.hasAttribute('tabindex')).toBe(false);
	const primary = row.querySelectorAll<HTMLAnchorElement>('a[tabindex="0"]');
	expect(primary).toHaveLength(1);
	primary[0].click();
	expect(goto).toHaveBeenCalledTimes(1);
});

it('restores local sort through the route snapshot without overriding URL filters', async () => {
	await show();
	const durationSort = [...target.querySelectorAll<HTMLButtonElement>('th button')].find((button) =>
		button.textContent?.includes('Длительность')
	)!;
	durationSort.click();
	flushSync();
	expect(target.querySelector('[aria-sort="ascending"]')?.textContent).toContain('Длительность');
	const saved = component!.snapshot.capture();
	await unmount(component!);
	component = undefined;
	await show();
	component!.snapshot.restore(saved);
	flushSync();
	expect(component!.snapshot.capture()).toEqual(saved);
	expect(page.url.searchParams.get('sentiment')).toBe('negative');
});

it('keeps filtered rows and input in route-owned data for history remount instead of a private shallow fetch', async () => {
	mockPage.url = new URL('http://localhost/dashboard/calls');
	vi.mocked(api.listCalls).mockImplementation(async (options) => ({
		items: [
			{
				...call,
				id: options!.query!.search ? 'matched' : 'unfiltered'
			}
		],
		total: options!.query!.search ? 9 : 94,
		page: 1,
		page_size: 20
	}));
	await show();
	const input = target.querySelector<HTMLInputElement>('#search')!;
	input.value = '79990020001';
	input.dispatchEvent(new Event('input', { bubbles: true }));
	await vi.waitFor(() => expect(target.textContent).toContain(m.pagination_showing({ from: 1, to: 9, total: 9 })));
	const created = [...target.querySelectorAll<HTMLButtonElement>('th button')].find((button) =>
		button.textContent?.includes('Создан')
	)!;
	created.click();
	flushSync();
	const saved = component!.snapshot.capture();
	target.querySelector<HTMLAnchorElement>('a[href="/dashboard/calls/matched?t=1000"]')!.click();
	await unmount(component!);
	component = undefined;
	mountPage();
	component!.snapshot.restore(saved);
	flushSync();
	expect(target.querySelector<HTMLInputElement>('#search')!.value).toBe('79990020001');
	expect(target.textContent).toContain(m.pagination_showing({ from: 1, to: 9, total: 9 }));
	expect(target.querySelector('a[href="/dashboard/calls/unfiltered?t=1000"]')).toBeNull();
	expect(target.querySelector('[aria-sort="ascending"]')?.textContent).toContain('Создан');
	expect(depends).toHaveBeenCalledWith('alloya:calls');
	expect(vi.mocked(goto).mock.calls.every(([, options]) => !options?.shallow)).toBe(true);
	expect(goto).toHaveBeenCalledWith('http://localhost/dashboard/calls?search=79990020001', {
		replace: true,
		reset: false,
		state: {},
		invalidate: ['alloya:calls']
	});
});

it('does not erase a newer search draft when an earlier native filter navigation settles', async () => {
	mockPage.url = new URL('http://localhost/dashboard/calls');
	await show();
	let release!: () => void;
	vi.mocked(goto).mockImplementationOnce(async (destination) => {
		const url = new URL(destination, page.url.href);
		const data = await loaded(url);
		await new Promise<void>((resolve) => {
			release = resolve;
		});
		mockPage.url = url;
		routeData.set(data);
		flushSync();
	});
	const input = target.querySelector<HTMLInputElement>('#search')!;
	input.value = 'first';
	input.dispatchEvent(new Event('input', { bubbles: true }));
	await vi.waitFor(() => expect(release).toBeTypeOf('function'));
	input.value = 'newer';
	input.dispatchEvent(new Event('input', { bubbles: true }));
	release();
	await vi.waitFor(() => expect(page.url.searchParams.get('search')).toBe('first'));
	expect(input.value).toBe('newer');
	await vi.waitFor(() => expect(page.url.searchParams.get('search')).toBe('newer'));
	expect(input.value).toBe('newer');
});
