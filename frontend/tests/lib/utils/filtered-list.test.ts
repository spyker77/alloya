import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createFilteredList } from '$lib/utils/filtered-list.svelte';
import { SEARCH_DEBOUNCE_MS } from '$lib/constants';

function makeList(
	load: (page: number, signal: AbortSignal) => Promise<{ total: number; page: number } | undefined>,
	seed: { initialTotal: number; initialPage: number } = { initialTotal: 0, initialPage: 1 }
) {
	return createFilteredList({ pageSize: 20, load, onError: () => 'boom', ...seed });
}

describe('createFilteredList', () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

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

	it('aborts the previous request when a newer one starts', async () => {
		const seen: AbortSignal[] = [];
		const load = vi.fn(async (page: number, signal: AbortSignal) => {
			seen.push(signal);
			return { total: 40, page };
		});
		const list = makeList(load);

		await list.reload();
		await list.reload();

		expect(seen[0].aborted).toBe(true);
		expect(seen[1].aborted).toBe(false);
	});

	it('dispose clears the pending debounce and aborts in flight — the unmount leak', async () => {
		const seen: AbortSignal[] = [];
		const load = vi.fn(async (page: number, signal: AbortSignal) => {
			seen.push(signal);
			return { total: 40, page };
		});
		const list = makeList(load);

		await list.reload();
		list.search(); // a search is queued when the user navigates away
		list.dispose();

		await vi.advanceTimersByTimeAsync(SEARCH_DEBOUNCE_MS * 4);
		expect(load).toHaveBeenCalledTimes(1); // the queued search never fired
		expect(seen[0].aborted).toBe(true); // and the in-flight request was cancelled
	});

	it('does not surface our own abort as an error', async () => {
		const load = vi.fn(async () => {
			throw Object.assign(new Error('aborted'), { name: 'AbortError' });
		});
		const list = makeList(load);

		await list.reload();
		expect(list.error).toBe('');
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
