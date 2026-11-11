import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { flushSync } from 'svelte';
import { mountFilteredList, type FilteredListHarness } from './filtered-list-harness.svelte';
import { SEARCH_DEBOUNCE_MS } from '#lib/constants.js';

const settle = async () => {
	flushSync();
	await vi.advanceTimersByTimeAsync(0);
};

let mounted: FilteredListHarness[] = [];

function harness(
	load: (page: number, signal: AbortSignal) => Promise<{ total: number; page: number } | undefined>,
	seed: { initialTotal: number; initialPage: number } = { initialTotal: 0, initialPage: 1 }
) {
	const h = mountFilteredList(load, seed.initialTotal, seed.initialPage);
	mounted.push(h);
	return h;
}

function makeList(
	load: (page: number, signal: AbortSignal) => Promise<{ total: number; page: number } | undefined>,
	seed: { initialTotal: number; initialPage: number } = { initialTotal: 0, initialPage: 1 }
) {
	return harness(load, seed).list;
}

describe('createFilteredList', () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => {
		for (const h of mounted) h.destroy();
		mounted = [];
		vi.useRealTimers();
	});

	it('adopts the server-rendered total before any client load', () => {
		const load = vi.fn(async (page: number) => ({ total: 40, page }));
		const list = makeList(load, { initialTotal: 40, initialPage: 2 });

		// A page gating its list on list.total renders the empty state forever otherwise: nothing calls load.
		expect(list.total).toBe(40);
		expect(list.totalPages).toBe(2);
		expect(list.page).toBe(2);
		expect(load).not.toHaveBeenCalled();
	});

	it('pages on the seeded total without a warm-up load', async () => {
		const load = vi.fn(async (page: number) => ({ total: 100, page }));
		const list = makeList(load, { initialTotal: 100, initialPage: 1 });

		await list.goTo(4);
		expect(list.page).toBe(4);
		expect(load).toHaveBeenCalledTimes(1);
	});

	it('debounces search and collapses a burst into one load', async () => {
		const load = vi.fn(async () => ({ total: 40, page: 1 }));
		const list = makeList(load);

		list.search();
		list.search();
		list.search();
		expect(load).not.toHaveBeenCalled();

		await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS);
		expect(load).toHaveBeenCalledTimes(1);
	});

	it.each([
		['a fast typist', 150],
		['a search-box cadence', 400]
	])('collapses a whole word typed at %s into one request', async (_label, intervalMs) => {
		const load = vi.fn(async () => ({ total: 40, page: 1 }));
		const list = makeList(load);

		for (const _ of 'доставка') {
			list.search();
			await vi.advanceTimersByTimeAsync(intervalMs);
		}
		await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS);

		expect(load).toHaveBeenCalledTimes(1);
	});

	it('abandons the in-flight request the moment the query changes', async () => {
		const seen: AbortSignal[] = [];
		const load = vi.fn(async (page: number, signal: AbortSignal) => {
			seen.push(signal);
			await new Promise((resolve) => setTimeout(resolve, 2000));
			return { total: 40, page };
		});
		const list = makeList(load);

		list.search();
		await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS);
		expect(seen).toHaveLength(1);
		expect(seen[0].aborted).toBe(false);

		list.search();
		expect(seen[0].aborted).toBe(true); // before the replacement is even scheduled, not when it starts
		expect(load).toHaveBeenCalledTimes(1);
	});

	it('resets to the first page when a filter changes', async () => {
		const load = vi.fn(async (page: number) => ({ total: 100, page }));
		const list = makeList(load);

		await list.reload(); // seeded at zero here, so paging is refused until a load reports the real total
		await list.goTo(3);
		expect(list.page).toBe(3);

		await list.apply();
		expect(list.page).toBe(1);
	});

	it('refuses to page outside the range', async () => {
		const load = vi.fn(async (page: number) => ({ total: 40, page }));
		const list = makeList(load);
		await list.reload();

		expect(list.totalPages).toBe(2);
		await list.goTo(0);
		await list.goTo(3);
		expect(list.page).toBe(1);
		expect(load).toHaveBeenCalledTimes(1); // neither out-of-range hop issued a request
	});

	it('keeps the displayed page on failure and retries the requested page', async () => {
		const pending = Promise.withResolvers<{ total: number; page: number }>();
		const load = vi.fn().mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ total: 40, page: 2 });
		const list = makeList(load, { initialTotal: 40, initialPage: 1 });
		const request = list.goTo(2);
		expect(list.page).toBe(1);
		pending.reject(new Error('offline'));
		await request;
		expect(list.page).toBe(1);
		expect(list.error).toBe('boom');
		const retry = list.reload();
		expect(list.error).toBe('boom');
		await retry;
		expect(list.page).toBe(2);
		expect(list.error).toBe('');
		expect(load.mock.calls.map(([page]) => page)).toEqual([2, 2]);
	});

	it('ignores a late result after a newer page has loaded', async () => {
		const pending = Promise.withResolvers<{ total: number; page: number }>();
		const load = vi.fn().mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ total: 60, page: 3 });
		const list = makeList(load, { initialTotal: 60, initialPage: 1 });
		const older = list.goTo(2);
		await list.goTo(3);
		expect(load.mock.calls[0][1].aborted).toBe(true);
		pending.resolve({ total: 30, page: 2 });
		await older;
		expect([list.page, list.total]).toEqual([3, 60]);
	});

	it('cancels an active load on disposal and clears a queued search', async () => {
		const pending = Promise.withResolvers<{ page: number; total: number }>();
		const load = vi.fn().mockReturnValue(pending.promise);
		const list = makeList(load);
		const active = list.reload();
		list.dispose();
		expect(load.mock.calls[0][1].aborted).toBe(true);
		pending.resolve({ page: 3, total: 60 });
		await active;
		expect(list.page).toBe(1);
		list.search();
		list.dispose();
		await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS);
		expect(load).toHaveBeenCalledTimes(1);
	});

	it('does not surface our own abort as an error', async () => {
		const load = vi.fn(async () => {
			throw Object.assign(new Error('aborted'), { name: 'AbortError' });
		});
		const list = makeList(load);

		await list.reload();
		expect(list.error).toBe('');
	});

	it('re-seeds when the server re-runs load, instead of pinning the first snapshot', async () => {
		const load = vi.fn(async (page: number) => ({ total: 91, page }));
		const h = harness(load, { initialTotal: 91, initialPage: 3 });

		expect(h.list.total).toBe(91);
		expect(h.list.totalPages).toBe(5);

		h.reseed(120, 3);
		await settle();

		expect(h.list.total).toBe(120);
		expect(h.list.totalPages).toBe(6);
		expect(load).not.toHaveBeenCalled();
	});

	it('steps back when a removal empties the last page', async () => {
		let total = 21;
		const load = vi.fn(async (page: number) => ({ total, page }));
		const list = makeList(load, { initialTotal: 21, initialPage: 2 });

		total = 20;
		await list.refreshAfterRemoval();

		expect(list.page).toBe(1);
		expect(list.totalPages).toBe(1);
	});

	it('stays put when a removal leaves the page inhabited', async () => {
		let total = 25;
		const load = vi.fn(async (page: number) => ({ total, page }));
		const list = makeList(load, { initialTotal: 25, initialPage: 2 });

		total = 24;
		await list.refreshAfterRemoval();

		expect(list.page).toBe(2);
		expect(list.total).toBe(24);
	});

	it('never lands on page zero when the last row in the list is removed', async () => {
		let total = 1;
		const load = vi.fn(async (page: number) => ({ total, page }));
		const list = makeList(load, { initialTotal: 1, initialPage: 1 });

		total = 0;
		await list.refreshAfterRemoval();

		expect(list.page).toBe(1);
		expect(list.totalPages).toBe(1);
	});

	it('surfaces a real failure', async () => {
		const load = vi.fn(async () => {
			throw new Error('500');
		});
		const list = makeList(load);

		await list.reload();
		expect(list.error).toBe('boom');
	});
});
