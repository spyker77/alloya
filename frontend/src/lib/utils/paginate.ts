/** Page through a list endpoint until all ``total`` items are collected. */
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
