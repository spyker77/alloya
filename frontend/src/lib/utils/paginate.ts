import type { page } from '$app/state';

export const DEFAULT_PAGE_SIZE = 20;

export function buildListUrl(
	current: typeof page.url,
	filters: Record<string, string | undefined>,
	targetPage: number,
	pageSize: number
): string {
	const url = new URL(current.href);
	const applied: Record<string, string | undefined> = {
		...filters,
		page: targetPage > 1 ? String(targetPage) : undefined,
		page_size: pageSize === DEFAULT_PAGE_SIZE ? undefined : String(pageSize)
	};
	for (const [key, value] of Object.entries(applied)) {
		if (value === undefined || value === '') url.searchParams.delete(key);
		else url.searchParams.set(key, value);
	}
	return url.toString();
}

export async function collectPaged<T>(
	fetchPage: (page: number, pageSize: number) => Promise<{ items: T[]; total: number }>,
	pageSize: number = 100
): Promise<T[]> {
	const all: T[] = [];
	let page = 1;
	while (true) {
		const response = await fetchPage(page, pageSize);
		all.push(...response.items);
		if (response.items.length === 0 || all.length >= response.total) break;
		page += 1;
	}
	return all;
}
