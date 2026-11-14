import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { goto, invalidate } from '$app/navigation';
import { page } from '$app/state';
import { ApiValidationError } from '#lib/api/client.js';
import * as api from '#lib/api/generated/index.js';
import { downloadCsv } from '#lib/utils/csv.js';
import type { CallSummaryResponse } from '#lib/api/generated/index.js';
import * as m from '#lib/i18n/messages-shared.js';
import { createMockPhoneNumber } from '../../../setup';
import * as mDashboard from '#lib/i18n/messages-dashboard.js';
import Calls from '../../../../src/routes/dashboard/calls/+page.svelte';
import { load } from '../../../../src/routes/dashboard/calls/+page';
import { load as loadMetadata } from '../../../../src/routes/dashboard/calls/+layout';

const mockPage = vi.hoisted(() => ({ url: new URL('http://localhost/dashboard/calls'), state: {} }));
const mockNavigating = vi.hoisted(() => ({ to: null as { url: URL } | null }));
vi.mock('#lib/utils/csv.js', () => ({ downloadCsv: vi.fn() }));
vi.mock('$app/state', () => ({ page: mockPage, navigating: mockNavigating }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), invalidate: vi.fn() }));
vi.mock('#lib/api/generated/index.js', async (original) => ({
	...(await original<typeof api>()),
	listCalls: vi.fn(),
	listAssistants: vi.fn(),
	listPhoneNumbers: vi.fn(),
	queueDialRequest: vi.fn(),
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
	return await loadMetadata({ route: { id }, url: page.url, depends } as Parameters<typeof loadMetadata>[0]);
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
	mockNavigating.to = null;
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
	vi.mocked(api.getAnalyticsSummary).mockRejectedValueOnce(
		new ApiValidationError('invalid UUID', { assistant_id: 'invalid UUID' })
	);
	expect((await loadedMetadata('/dashboard/calls')).summary).toBeNull();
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

it('keeps an empty assistant journal scoped and its reset reachable', async () => {
	mockPage.url.search = '?assistant_id=assistant';
	vi.mocked(api.getAnalyticsSummary).mockImplementation(
		async (options) =>
			({
				total_calls: options?.query?.assistant_id === 'assistant' ? 0 : 97
			}) as api.GetAnalyticsSummaryResponse
	);
	vi.mocked(api.listCalls).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 20 });
	await show();
	expect(api.getAnalyticsSummary).toHaveBeenCalledWith(
		expect.objectContaining({ query: { assistant_id: 'assistant' } })
	);
	expect(target.textContent).not.toContain(mDashboard.calls_nocalls());
	const clear = [...target.querySelectorAll('button')].find(
		(button) => button.textContent?.trim() === m.common_clearfilters()
	);
	expect(clear).toBeDefined();
	clear!.click();
	await vi.waitFor(() => expect(page.url.searchParams.has('assistant_id')).toBe(false));
	expect((await loadedMetadata('/dashboard/calls')).summary?.total_calls).toBe(97);
});

it('exports the original assistant’s calls when the journal is reset during pagination', async () => {
	await show();
	const firstPage = Promise.withResolvers<void>();
	vi.mocked(api.listCalls).mockImplementation(async (options) => {
		const { assistant_id, page, page_size } = options!.query!;
		if (page_size === 100 && page === 1) await firstPage.promise;
		const item = { ...call, called_number: assistant_id ? '+74950000001' : '+74950000002' };
		return { items: Array(page === 1 ? 100 : 1).fill(item), total: 101, page: page!, page_size: page_size! };
	});
	const button = (label: string) =>
		[...target.querySelectorAll('button')].find((btn) => btn.textContent?.trim() === label)!;
	button(mDashboard.calls_exportcsv()).click();
	await vi.waitFor(() => expect(vi.mocked(api.listCalls).mock.lastCall?.[0]?.query?.page_size).toBe(100));
	button(m.common_clearfilters()).click();
	await vi.waitFor(() => expect(page.url.searchParams.has('assistant_id')).toBe(false));
	firstPage.resolve();
	await vi.waitFor(() => expect(downloadCsv).toHaveBeenCalledOnce());
	const rows = vi.mocked(downloadCsv).mock.lastCall![2];
	expect(rows).toHaveLength(101);
	expect(new Set(rows.map((row) => row[1]))).toEqual(new Set(['+74950000001']));
});

it('shows the first call after leaving an empty list and re-entering from detail', async () => {
	mockPage.url.search = '';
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

it.each([true, false])('keeps a trial dial bound to the chosen number (eligible: %s)', async (eligible) => {
	const chosen = createMockPhoneNumber({ phone_number: '+74951234501', supports_outbound: eligible });
	const other = createMockPhoneNumber({ phone_number: '+74951234502' });
	mockPage.url.searchParams.set('from', chosen.id);
	vi.mocked(api.listPhoneNumbers).mockResolvedValue({ items: [other, chosen], total: 2, page: 1, page_size: 100 });
	vi.mocked(api.listAssistants).mockResolvedValue({
		items: [
			{ id: 'first', name: 'Борис' },
			{ id: 'assistant', name: 'Марина' }
		] as api.AssistantResponse[],
		total: 2,
		page: 1,
		page_size: 100
	});
	const finalAck = Promise.withResolvers<api.QueueDialRequestResponse>();
	vi.mocked(api.queueDialRequest).mockImplementation(() => finalAck.promise);
	if (eligible) {
		vi.mocked(api.queueDialRequest)
			.mockRejectedValueOnce(new TypeError('Lost response'))
			.mockRejectedValueOnce(new TypeError('Second lost response'));
	}
	await show();
	await vi.waitFor(() =>
		expect(target.querySelector('#fromNumber')?.textContent).toContain(
			eligible ? chosen.phone_number : mDashboard.calls_form_fromnumber()
		)
	);
	expect(api.queueDialRequest).not.toHaveBeenCalled();
	if (eligible) {
		target
			.querySelector('#assistant')!
			.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
		const chosenAssistant = () =>
			[...document.querySelectorAll('[role="option"]')].find((option) => option.textContent?.trim() === 'Марина');
		await vi.waitFor(() => expect(chosenAssistant()).toBeDefined());
		chosenAssistant()!.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
		await invalidate('alloya:calls-metadata');
	}
	const recipient = target.querySelector<HTMLInputElement>('#toNumber')!;
	recipient.value = '+79991234560';
	recipient.dispatchEvent(new Event('input', { bubbles: true }));
	flushSync();
	const form = recipient.closest('form')!;
	expect(form.querySelector<HTMLButtonElement>('[type=submit]')!.disabled).toBe(!eligible);
	form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
	if (eligible) {
		const submit = form.querySelector<HTMLButtonElement>('[type=submit]')!;
		await vi.waitFor(() => {
			flushSync();
			expect(submit.disabled).toBe(false);
		});
		form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
		await vi.waitFor(() => expect(api.queueDialRequest).toHaveBeenCalledTimes(2));
		const [first, retry] = vi.mocked(api.queueDialRequest).mock.calls.map(([request]) => request.body);
		expect(first).toEqual({
			phone_number_id: chosen.id,
			assistant_id: 'assistant',
			called_number: '+79991234560',
			client_reference: expect.any(String)
		});
		expect(retry).toEqual(first);
		await vi.waitFor(() => {
			flushSync();
			expect(submit.disabled).toBe(false);
		});
		recipient.value = '+79991234561';
		recipient.dispatchEvent(new Event('input', { bubbles: true }));
		flushSync();
		form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
		await vi.waitFor(() => expect(api.queueDialRequest).toHaveBeenCalledTimes(3));
		const lastRequest = vi.mocked(api.queueDialRequest).mock.lastCall![0];
		expect(lastRequest.body.client_reference).not.toBe(first.client_reference);
		await unmount(component!);
		component = undefined;
		expect(lastRequest.signal?.aborted).toBe(true);
	} else {
		expect(target.textContent).toContain(mDashboard.calls_form_from_unavailable());
		expect(api.queueDialRequest).not.toHaveBeenCalled();
		target
			.querySelector('#fromNumber')!
			.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
		await vi.waitFor(() =>
			expect(document.querySelector('[role="option"]')?.textContent).toContain(other.phone_number)
		);
		document.querySelector('[role="option"]')!.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }));
		flushSync();
		expect(target.textContent).not.toContain(mDashboard.calls_form_from_unavailable());
		form.querySelector<HTMLButtonElement>('[type=submit]')!.click();
		await vi.waitFor(() => expect(api.queueDialRequest).toHaveBeenCalledTimes(1));
		expect(vi.mocked(api.queueDialRequest).mock.lastCall![0].body.phone_number_id).toBe(other.id);
		mockNavigating.to = { url: new URL('/dashboard/assistants', page.url.href) };
	}
	finalAck.resolve({ call_id: 'new-call' } as api.QueueDialRequestResponse);
	await new Promise((resolve) => setTimeout(resolve, 0));
	expect(vi.mocked(goto).mock.calls.map(([destination]) => String(destination))).not.toContain(
		'/dashboard/calls/new-call'
	);
});
