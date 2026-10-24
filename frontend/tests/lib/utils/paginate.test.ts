import { describe, it, expect, vi } from 'vitest';
import type { page } from '$app/state';
import { buildListUrl, collectPaged } from '#lib/utils/paginate.js';

type Page<T> = { items: T[]; total: number };

function pageOf<T>(items: T[], total: number): Page<T> {
	return { items, total };
}

it('copies the route URL while retaining unrelated query and hash through filter and page changes', () => {
	const current: typeof page.url = new URL(
		'https://alloya.example/dashboard/calls?source=push&search=old&page=3&page_size=50#transcript'
	);
	const original = current.href;
	const filtered = new URL(buildListUrl(current, { search: 'новый', status: 'completed' }, 2, 50));
	expect(filtered.pathname).toBe('/dashboard/calls');
	expect(Object.fromEntries(filtered.searchParams)).toEqual({
		source: 'push',
		search: 'новый',
		page: '2',
		page_size: '50',
		status: 'completed'
	});
	expect(filtered.hash).toBe('#transcript');
	expect(buildListUrl(current, { search: undefined }, 1, 20)).toBe(
		'https://alloya.example/dashboard/calls?source=push#transcript'
	);
	expect(current.href).toBe(original);
});

describe('collectPaged', () => {
	it('fetches a single page when items.length >= total', async () => {
		const fetchPage = vi.fn<(page: number, pageSize: number) => Promise<Page<number>>>(async () =>
			pageOf([1, 2, 3], 3)
		);

		const all = await collectPaged(fetchPage);

		expect(all).toEqual([1, 2, 3]);
		expect(fetchPage).toHaveBeenCalledTimes(1);
		expect(fetchPage).toHaveBeenCalledWith(1, 100);
	});

	it('concatenates items across multiple pages until total is reached', async () => {
		const fetchPage = vi.fn<(page: number, pageSize: number) => Promise<Page<number>>>(async (page, size) => {
			const start = (page - 1) * size;
			const all = Array.from({ length: 250 }, (_, i) => i + 1);
			return pageOf(all.slice(start, start + size), all.length);
		});

		const all = await collectPaged(fetchPage);

		expect(all).toHaveLength(250);
		expect(all[0]).toBe(1);
		expect(all[249]).toBe(250);
		// 250 items with default pageSize=100 → 3 pages (100, 100, 50)
		expect(fetchPage).toHaveBeenCalledTimes(3);
		expect(fetchPage).toHaveBeenNthCalledWith(1, 1, 100);
		expect(fetchPage).toHaveBeenNthCalledWith(2, 2, 100);
		expect(fetchPage).toHaveBeenNthCalledWith(3, 3, 100);
	});

	it('respects a custom pageSize', async () => {
		const fetchPage = vi.fn<(page: number, pageSize: number) => Promise<Page<number>>>(async (page, size) => {
			const start = (page - 1) * size;
			const all = [1, 2, 3, 4, 5];
			return pageOf(all.slice(start, start + size), all.length);
		});

		const all = await collectPaged(fetchPage, 2);

		expect(all).toEqual([1, 2, 3, 4, 5]);
		expect(fetchPage).toHaveBeenCalledTimes(3); // 2 + 2 + 1
		expect(fetchPage).toHaveBeenNthCalledWith(1, 1, 2);
	});

	it('stops immediately on an empty first page (total=0)', async () => {
		const fetchPage = vi.fn<(page: number, pageSize: number) => Promise<Page<number>>>(async () => pageOf([], 0));

		const all = await collectPaged(fetchPage);

		expect(all).toEqual([]);
		expect(fetchPage).toHaveBeenCalledTimes(1);
	});

	it('stops on an empty page even if total claims more (guards against inconsistent server)', async () => {
		// Server returns empty page 1 but claims total=999. We must not
		// loop forever — empty items[] short-circuits.
		const fetchPage = vi.fn<(page: number, pageSize: number) => Promise<Page<number>>>(async () => pageOf([], 999));

		const all = await collectPaged(fetchPage);

		expect(all).toEqual([]);
		expect(fetchPage).toHaveBeenCalledTimes(1);
	});
});
